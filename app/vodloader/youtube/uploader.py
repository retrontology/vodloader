"""
The upload queue.

A video is queued when its post-processing finishes, if its channel has
uploads switched on. The queue is the youtube_upload table, so it survives a
restart, and one Uploader works through it oldest first.
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Awaitable, Callable, Dict, Optional
from zoneinfo import ZoneInfo

from vodloader import config as app_config
from vodloader.models import (
    ChannelConfig, TwitchChannel, TwitchStream, VideoFile, YouTubeAccount, YouTubePlaylist, YouTubeUpload,
)
from vodloader.models.YouTubeUpload import FAILED, FINISHING, QUEUED, UPLOADED, UPLOADING

from .auth import AccessToken, OAuthClient
from .client import DEFAULT_CHUNK_SIZE, YouTubeAPI, upload_file
from .errors import PlaylistNotFound, QuotaExceeded, SignInRequired, TransientError
from .http import Request, request as default_request
from .metadata import DEFAULT_DESCRIPTION, DEFAULT_TITLE, StreamDetails, render_description, render_title

logger = logging.getLogger('vodloader.youtube.uploader')

PRIVACY_OPTIONS = ('private', 'unlisted', 'public')
CATEGORY_GAMING = '20'
RETRY_DELAY = 300               # after an upload kept failing for network or server reasons
IDLE_CHECK = 300                # how often an idle queue is looked at again regardless
QUOTA_MARGIN = 300              # wait this long past the reset before trying again

# Set to make a waiting Uploader look at the queue now.
_wake = asyncio.Event()


def wake() -> None:
    """Have the upload queue looked at now: something that was holding it up may have changed."""
    _wake.set()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def seconds_until_quota_reset(now: datetime) -> float:
    """The YouTube API's daily quota resets at midnight Pacific time."""
    pacific = now.astimezone(ZoneInfo('America/Los_Angeles'))
    midnight = (pacific + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return (midnight - pacific).total_seconds() + QUOTA_MARGIN


def default_privacy() -> str:
    privacy = (app_config.YOUTUBE_DEFAULT_PRIVACY or '').lower()
    return privacy if privacy in PRIVACY_OPTIONS else 'private'


async def queue_upload(video: VideoFile, now: Callable[[], datetime] = utcnow) -> Optional[YouTubeUpload]:
    """Queue a finished video for upload if its channel uploads. Does nothing if it is already known."""
    config = await ChannelConfig.get(id=video.channel)
    if not config or not config.enable_youtube_upload:
        return None
    existing = await YouTubeUpload.get(id=video.id)
    if existing:
        return existing
    upload = YouTubeUpload(id=video.id, queued_at=now())
    await upload.save()
    logger.info(f'Queued video {video.id} for upload to YouTube')
    _wake.set()
    return upload


async def requeue_upload(video_id: str, now: Callable[[], datetime] = utcnow) -> YouTubeUpload:
    """Queue a video whatever its channel's setting, or queue a failed upload again."""
    upload = await YouTubeUpload.get(id=video_id)
    if upload is None:
        upload = YouTubeUpload(id=video_id, queued_at=now())
    elif upload.status == FAILED:
        upload.status, upload.error = (FINISHING if upload.youtube_id else QUEUED), None
    await upload.save()
    _wake.set()
    return upload


class _Blocked(Exception):
    """This upload cannot go ahead for now; the reason is the message."""


class Uploader:

    def __init__(
        self,
        oauth: OAuthClient,
        request: Request = default_request,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        now: Callable[[], datetime] = utcnow,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        max_retries: int = 8,
    ) -> None:
        self._oauth = oauth
        self._request = request
        self._sleep = sleep
        self._now = now
        self._chunk_size = chunk_size
        self._max_retries = max_retries
        self._tokens: Dict[str, AccessToken] = {}       # refresh token -> its access tokens
        self._paused_until: Optional[datetime] = None   # out of quota until then
        self._retry_at: Dict[str, datetime] = {}        # upload ID -> when to try it again

    async def run(self) -> None:
        """Work through the queue until cancelled."""
        logger.info('YouTube upload queue started')
        while True:
            try:
                wait = await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f'Unexpected error in the upload queue: {e}')
                wait = 60
            if wait == 0:
                continue
            _wake.clear()
            try:
                await asyncio.wait_for(_wake.wait(), timeout=min(wait, IDLE_CHECK) if wait else IDLE_CHECK)
            except asyncio.TimeoutError:
                pass

    async def run_once(self) -> Optional[float]:
        """
        Handle the next upload that can go ahead. Returns how long to wait
        before looking again: 0 when there may be more to do right away, None
        when the queue has nothing that can be done.
        """
        now = self._now()
        if self._paused_until:
            if now < self._paused_until:
                return (self._paused_until - now).total_seconds()
            self._paused_until = None

        soonest_retry: Optional[datetime] = None
        for upload in await YouTubeUpload.pending():
            retry_at = self._retry_at.get(upload.id)
            if retry_at and now < retry_at:
                soonest_retry = min(soonest_retry or retry_at, retry_at)
                continue
            try:
                await self._process(upload)
            except _Blocked as e:
                await self._note(upload, str(e))
                continue
            except QuotaExceeded as e:
                wait = seconds_until_quota_reset(now)
                self._paused_until = now + timedelta(seconds=wait)
                logger.error(f'YouTube quota used up ({e}); uploads paused for {wait / 3600:.1f} hours')
                await self._note(upload, f'Waiting for YouTube quota to reset: {e}')
                return wait
            except SignInRequired as e:
                continue                                # already recorded by _process
            except TransientError as e:
                self._retry_at[upload.id] = now + timedelta(seconds=RETRY_DELAY)
                logger.warning(f'Upload of video {upload.id} will be retried in {RETRY_DELAY}s: {e}')
                await self._note(upload, f'Will retry: {e}')
                return RETRY_DELAY
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f'Upload of video {upload.id} failed: {e}')
                upload.status = FAILED
                await self._note(upload, str(e))
            self._retry_at.pop(upload.id, None)
            return 0

        if soonest_retry:
            return max((soonest_retry - now).total_seconds(), 1)
        return None

    async def _note(self, upload: YouTubeUpload, error: Optional[str]) -> None:
        error = error[:1024] if error else None
        if upload.error != error or upload.status == FAILED:
            upload.error = error
            await upload.save()

    def _api(self, account: YouTubeAccount) -> YouTubeAPI:
        token = self._tokens.get(account.refresh_token)
        if token is None:
            token = self._tokens[account.refresh_token] = AccessToken(
                self._oauth, account.refresh_token, self._request)
        return YouTubeAPI(token, self._request)

    async def _account_for(self, config: ChannelConfig) -> YouTubeAccount:
        if config.youtube_account:
            account = await YouTubeAccount.get(id=config.youtube_account)
            if account is None:
                raise _Blocked(f'YouTube account {config.youtube_account} is not signed in')
        else:
            accounts = list(await YouTubeAccount.all() or [])
            if len(accounts) != 1:
                raise _Blocked(
                    'No YouTube account chosen for this channel'
                    + (' and none is signed in' if not accounts else ' and more than one is signed in'))
            account = accounts[0]
        if account.needs_sign_in:
            raise _Blocked(f'YouTube account "{account.title}" needs to sign in again')
        return account

    async def _process(self, upload: YouTubeUpload) -> None:
        video = await VideoFile.get(id=upload.id)
        if video is None:
            raise RuntimeError('The video record no longer exists')
        config = await ChannelConfig.get(id=video.channel) or ChannelConfig(id=video.channel)
        channel = await TwitchChannel.get(id=video.channel)
        channel_name = channel.name if channel else str(video.channel)
        account = await self._account_for(config)
        api = self._api(account)
        privacy = config.youtube_privacy or default_privacy()

        try:
            if not upload.youtube_id:
                await self._upload(api, upload, video, config, account, channel_name, privacy)
            await self._add_to_playlist(api, upload, config, account, channel_name, privacy)
        except SignInRequired as e:
            account.needs_sign_in = True
            await account.save()
            logger.error(f'YouTube account "{account.title}" has to sign in again: {e}')
            await self._note(upload, f'YouTube account "{account.title}" needs to sign in again')
            raise

        if config.delete_after_upload:
            await self._delete_local_files(video)
        upload.status, upload.error = UPLOADED, None
        await upload.save()
        logger.info(f'Video {video.id} is on YouTube as {upload.youtube_id}')

    async def _upload(
        self, api: YouTubeAPI, upload: YouTubeUpload, video: VideoFile, config: ChannelConfig,
        account: YouTubeAccount, channel_name: str, privacy: str,
    ) -> None:
        path = video.transcode_path
        if not path or not Path(path).is_file():
            raise RuntimeError(f'The video file is missing: {path}')

        details = await self._stream_details(video, channel_name)
        metadata = {
            'snippet': {
                'title': render_title(config.youtube_title_template or DEFAULT_TITLE, details),
                'description': render_description(
                    config.youtube_description_template or DEFAULT_DESCRIPTION, details),
                'categoryId': CATEGORY_GAMING,
            },
            'status': {'privacyStatus': privacy, 'selfDeclaredMadeForKids': False},
        }

        if upload.account != account.id:
            upload.session_url = None           # a session belongs to the account that opened it
        upload.status, upload.account = UPLOADING, account.id
        await upload.save()

        async def remember_session(url: Optional[str]) -> None:
            upload.session_url = url
            await upload.save()

        logger.info(f'Uploading video {video.id} to "{account.title}" as "{metadata["snippet"]["title"]}"')
        upload.youtube_id = await upload_file(
            api, Path(path), metadata, session_url=upload.session_url, on_session=remember_session,
            chunk_size=self._chunk_size, max_retries=self._max_retries, sleep=self._sleep)
        upload.status, upload.session_url, upload.uploaded_at = FINISHING, None, self._now()
        await upload.save()

    async def _stream_details(self, video: VideoFile, channel_name: str) -> StreamDetails:
        stream = await TwitchStream.get(id=video.stream)
        parts = list(await VideoFile.get_many(stream=video.stream))
        started = (stream.started_at if stream else None) or video.started_at
        return StreamDetails(
            title=stream.title if stream else '',
            category=stream.category_name if stream else '',
            date=started.strftime('%Y-%m-%d') if isinstance(started, datetime) else str(started)[:10],
            channel=channel_name,
            part=video.part or 1,
            parts=max(len(parts), video.part or 1),
        )

    async def _add_to_playlist(
        self, api: YouTubeAPI, upload: YouTubeUpload, config: ChannelConfig,
        account: YouTubeAccount, channel_name: str, privacy: str,
    ) -> None:
        name = config.youtube_playlist_name
        if name is None:
            name = app_config.YOUTUBE_DEFAULT_PLAYLIST_NAME or ''
        name = name.replace('{channel}', channel_name).strip()
        if not name:
            return

        playlist = await YouTubePlaylist.get(account=account.id, title=name)
        if playlist:
            try:
                await api.add_to_playlist(playlist.id, upload.youtube_id)
                return
            except PlaylistNotFound:
                logger.warning(f'Playlist "{name}" is gone from YouTube; making it again')
                await playlist.delete()

        playlist_id = await api.find_playlist(name)
        if playlist_id is None:
            playlist_id = await api.create_playlist(name, privacy)
            logger.info(f'Created playlist "{name}" on "{account.title}"')
        await YouTubePlaylist(id=playlist_id, account=account.id, title=name).save()
        await api.add_to_playlist(playlist_id, upload.youtube_id)

    async def _delete_local_files(self, video: VideoFile) -> None:
        for path in (video.transcode_path, video.path):
            if path:
                Path(path).unlink(missing_ok=True)
                logger.info(f'Deleted {path} after upload')
        # transcode_path stays set: a video without one would be picked up for
        # transcoding again at the next start.
        if video.path:
            video.path = None
            await video.save()
