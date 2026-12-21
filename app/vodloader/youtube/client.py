"""The parts of the YouTube Data API the app uses, and resumable upload on top of them."""

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

from .errors import (
    PlaylistNotFound, QuotaExceeded, SessionExpired, SignInRequired, TransientError, YouTubeError,
)
from .http import NetworkError, Request, Response, request as default_request

logger = logging.getLogger('vodloader.youtube.client')

API = 'https://www.googleapis.com/youtube/v3'
UPLOAD_URL = 'https://www.googleapis.com/upload/youtube/v3/videos'

CHUNK_MULTIPLE = 256 * 1024             # YouTube requires chunks in multiples of this
DEFAULT_CHUNK_SIZE = 32 * 1024 * 1024

_QUOTA_REASONS = {'quotaExceeded', 'dailyLimitExceeded', 'uploadLimitExceeded'}
_RATE_REASONS = {'rateLimitExceeded', 'userRateLimitExceeded'}


@dataclass(frozen=True)
class Progress:
    offset: int                         # bytes YouTube has so far
    video_id: Optional[str] = None      # set once the upload is complete


def _error(response: Response) -> YouTubeError:
    body = response.json()
    error = body.get('error') if isinstance(body, dict) else None
    reason, message = None, None
    if isinstance(error, dict):
        message = error.get('message')
        errors = error.get('errors') or []
        if errors and isinstance(errors[0], dict):
            reason = errors[0].get('reason')
    text = f'YouTube answered {response.status}' + (f' ({reason})' if reason else '') + (f': {message}' if message else '')
    if reason in _QUOTA_REASONS:
        return QuotaExceeded(text, response.status, reason)
    if response.status == 401:
        # _send already retried with a fresh access token, so access itself is gone.
        return SignInRequired(text, response.status, reason)
    if response.status >= 500 or response.status == 429 or reason in _RATE_REASONS:
        return TransientError(text, response.status, reason)
    if reason == 'playlistNotFound':
        return PlaylistNotFound(text, response.status, reason)
    return YouTubeError(text, response.status, reason)


class YouTubeAPI:
    """Calls made as one signed-in YouTube account."""

    def __init__(self, token: Any, request: Request = default_request) -> None:
        self._token = token             # an auth.AccessToken
        self._request = request

    async def _send(self, method: str, url: str, headers: Optional[Dict[str, str]] = None, **kwargs: Any) -> Response:
        """Make an authorized request. An answer that is not an error is returned as it is."""
        for attempt in (1, 2):
            authorized = {**(headers or {}), 'Authorization': f'Bearer {await self._token.get()}'}
            try:
                response = await self._request(method, url, headers=authorized, **kwargs)
            except NetworkError as e:
                raise TransientError(f'Could not reach YouTube: {e}') from e
            if response.status == 401 and attempt == 1:
                self._token.invalidate()        # expired early; get a new one and repeat
                continue
            return response
        return response

    async def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        response = await self._send(method, f'{API}/{path}', **kwargs)
        if response.status >= 300:
            raise _error(response)
        return response.json()

    async def my_channel(self) -> Tuple[str, str]:
        """The (ID, title) of the YouTube channel that signed in."""
        body = await self._call('GET', 'channels', params={'part': 'snippet', 'mine': 'true'})
        items = body.get('items') or []
        if not items:
            raise YouTubeError('This Google account has no YouTube channel')
        return items[0]['id'], items[0]['snippet']['title']

    # --- resumable upload ---

    async def start_upload(self, metadata: dict, size: int) -> str:
        """Open an upload session and return its URL, which stays valid for days."""
        response = await self._send(
            'POST', UPLOAD_URL,
            params={'uploadType': 'resumable', 'part': ','.join(metadata)},
            headers={'X-Upload-Content-Length': str(size), 'X-Upload-Content-Type': 'video/*'},
            json=metadata,
        )
        if response.status != 200 or 'location' not in response.headers:
            raise _error(response)
        return response.headers['location']

    def _progress(self, response: Response) -> Progress:
        if response.status in (200, 201):
            return Progress(offset=-1, video_id=response.json()['id'])
        if response.status == 308:
            received = response.headers.get('range')        # "bytes=0-12345"; absent when nothing arrived
            return Progress(offset=int(received.rsplit('-', 1)[1]) + 1 if received else 0)
        if response.status == 404:
            raise SessionExpired('The upload session no longer exists', 404)
        raise _error(response)

    async def upload_progress(self, session_url: str, size: int) -> Progress:
        """Ask how much of an upload YouTube has."""
        return self._progress(await self._send(
            'PUT', session_url, headers={'Content-Range': f'bytes */{size}', 'Content-Length': '0'}, data=b''))

    async def send_chunk(self, session_url: str, data: bytes, offset: int, size: int) -> Progress:
        return self._progress(await self._send(
            'PUT', session_url,
            headers={'Content-Range': f'bytes {offset}-{offset + len(data) - 1}/{size}'}, data=data))

    # --- playlists ---

    async def find_playlist(self, title: str) -> Optional[str]:
        """The ID of this account's playlist with that exact name, if there is one."""
        params = {'part': 'snippet', 'mine': 'true', 'maxResults': 50}
        while True:
            body = await self._call('GET', 'playlists', params=params)
            for item in body.get('items') or []:
                if item['snippet']['title'] == title:
                    return item['id']
            if not body.get('nextPageToken'):
                return None
            params = {**params, 'pageToken': body['nextPageToken']}

    async def create_playlist(self, title: str, privacy: str) -> str:
        body = await self._call(
            'POST', 'playlists', params={'part': 'snippet,status'},
            json={'snippet': {'title': title}, 'status': {'privacyStatus': privacy}})
        return body['id']

    async def add_to_playlist(self, playlist_id: str, video_id: str) -> None:
        """Append a video to a playlist. Raises PlaylistNotFound if the playlist is gone."""
        await self._call(
            'POST', 'playlistItems', params={'part': 'snippet'},
            json={'snippet': {'playlistId': playlist_id,
                              'resourceId': {'kind': 'youtube#video', 'videoId': video_id}}})


def _read(path: Path, offset: int, length: int) -> bytes:
    with open(path, 'rb') as file:
        file.seek(offset)
        return file.read(length)


async def _nothing(*args: Any) -> None:
    pass


async def upload_file(
    api: YouTubeAPI,
    path: Path,
    metadata: dict,
    session_url: Optional[str] = None,
    on_session: Callable[[Optional[str]], Awaitable[None]] = _nothing,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    max_retries: int = 8,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> str:
    """
    Upload a video and return its YouTube ID.

    Pass the session_url of an earlier attempt to continue it. on_session is
    told the URL of each session that is opened, so it can be stored and
    survive a restart. Network and server errors are retried from wherever
    YouTube says the upload got to; after max_retries in a row TransientError
    is raised and the session can still be continued later.
    """
    if chunk_size <= 0 or chunk_size % CHUNK_MULTIPLE:
        raise ValueError('chunk_size must be a multiple of 256 KiB')
    size = path.stat().st_size
    offset: Optional[int] = None        # None: ask YouTube where the upload stands
    failures = 0

    while True:
        try:
            if session_url is None:
                session_url = await api.start_upload(metadata, size)
                await on_session(session_url)
                offset = 0
            if offset is None:
                progress = await api.upload_progress(session_url, size)
            else:
                data = await asyncio.to_thread(_read, path, offset, chunk_size)
                progress = await api.send_chunk(session_url, data, offset, size)
            failures = 0
            if progress.video_id:
                return progress.video_id
            offset = progress.offset
        except SessionExpired:
            failures += 1
            if failures > max_retries:
                raise
            logger.warning(f'Upload session for {path.name} expired; starting again')
            session_url, offset = None, None
            await on_session(None)
        except TransientError as e:
            failures += 1
            if failures > max_retries:
                raise
            delay = min(2 ** failures, 300)
            logger.warning(f'Upload of {path.name} interrupted ({e}); retry {failures} in {delay}s')
            await sleep(delay)
            if session_url is not None:
                offset = None           # part of the chunk may have arrived
