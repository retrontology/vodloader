"""
A stand-in for Google's OAuth and YouTube Data API endpoints.

It is used in place of the HTTP layer, so the real request-building, error
handling and resumable upload code runs against it. It is strict where a
mistake would matter: wrong offsets, bad chunk sizes and stale tokens are
refused the way the real service refuses them.
"""

import json as jsonlib
import re
from urllib.parse import parse_qs, urlparse

from vodloader.youtube.http import NetworkError, Response

CHUNK_MULTIPLE = 256 * 1024


def error_body(status, reason, message='error'):
    return {'error': {'code': status, 'message': message, 'errors': [{'reason': reason}]}}


class FakeYouTube:

    def __init__(self, channel_id='UC123', channel_title='My Channel'):
        self.channel_id, self.channel_title = channel_id, channel_title
        self.client_id, self.client_secret = 'client-id', 'client-secret'
        self.codes = {'good-code': 'refresh-1'}      # authorization code -> refresh token
        self.refresh_tokens = {'refresh-1'}
        self.access_tokens = set()
        self.sessions = {}                           # session URL -> upload state
        self.videos = {}                             # video ID -> {'metadata', 'content'}
        self.playlists = {}                          # playlist ID -> {'title', 'privacy', 'videos'}
        self.quota_exceeded = False
        self.page_size = 50
        self.calls = []                              # (method, path) of every request
        self._faults = []
        self._counter = 0

    # --- test controls ---

    def fail(self, path_part, status=503, reason='backendError', times=1, method=None):
        """Answer the next matching request(s) with an error instead of handling them."""
        self._faults.append({'path': path_part, 'method': method, 'times': times,
                             'status': status, 'reason': reason})

    def drop_connection(self, path_part, times=1, keep_bytes=None, method=None):
        """Break the connection on the next matching request. With keep_bytes, an
        upload chunk is cut off after that many bytes arrived."""
        self._faults.append({'path': path_part, 'method': method, 'times': times,
                             'drop': True, 'keep_bytes': keep_bytes})

    def expire_access_tokens(self):
        self.access_tokens.clear()

    def revoke(self, refresh_token):
        self.refresh_tokens.discard(refresh_token)
        self.access_tokens.clear()

    def add_playlist(self, title, privacy='private'):
        playlist_id = self._next('PL')
        self.playlists[playlist_id] = {'title': title, 'privacy': privacy, 'videos': []}
        return playlist_id

    def count(self, method, path_part):
        return sum(1 for m, path in self.calls if m == method and path_part in path)

    # --- the HTTP layer ---

    async def request(self, method, url, *, headers=None, params=None, json=None, data=None, timeout=None):
        headers = {key.lower(): str(value) for key, value in (headers or {}).items()}
        parsed = urlparse(url)
        query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
        query.update({key: str(value) for key, value in (params or {}).items()})
        path = parsed.netloc + parsed.path
        self.calls.append((method, path))

        fault = self._take_fault(method, url)
        if fault and fault.get('drop'):
            if fault.get('keep_bytes') is not None and url in self.sessions:
                self.sessions[url]['received'] += bytes(data)[:fault['keep_bytes']]
            raise NetworkError('connection reset')
        if fault:
            return self._json(fault['status'], error_body(fault['status'], fault['reason']))

        if path == 'oauth2.googleapis.com/token':
            return self._token(data)
        if url in self.sessions or 'upload_id=' in url:
            return self._session(url, headers, data)

        token = headers.get('authorization', '').removeprefix('Bearer ')
        if token not in self.access_tokens:
            return self._json(401, error_body(401, 'authError', 'Invalid Credentials'))

        if path.endswith('/upload/youtube/v3/videos') and method == 'POST':
            return self._start_upload(headers, query, json)
        if path.endswith('/youtube/v3/channels') and method == 'GET':
            return self._json(200, {'items': [
                {'id': self.channel_id, 'snippet': {'title': self.channel_title}}]})
        if path.endswith('/youtube/v3/playlists') and method == 'GET':
            return self._list_playlists(query)
        if path.endswith('/youtube/v3/playlists') and method == 'POST':
            if self.quota_exceeded:
                return self._json(403, error_body(403, 'quotaExceeded'))
            playlist_id = self.add_playlist(json['snippet']['title'], json['status']['privacyStatus'])
            return self._json(200, {'id': playlist_id})
        if path.endswith('/youtube/v3/playlistItems') and method == 'POST':
            return self._add_to_playlist(json)
        return self._json(404, error_body(404, 'notFound'))

    # --- handlers ---

    def _next(self, prefix):
        self._counter += 1
        return f'{prefix}{self._counter}'

    def _take_fault(self, method, url):
        for fault in self._faults:
            if fault['path'] in url and fault['method'] in (None, method):
                fault['times'] -= 1
                if fault['times'] <= 0:
                    self._faults.remove(fault)
                return fault
        return None

    def _json(self, status, body, headers=None):
        return Response(status, {key.lower(): value for key, value in (headers or {}).items()},
                        jsonlib.dumps(body).encode())

    def _token(self, form):
        if form.get('client_id') != self.client_id or form.get('client_secret') != self.client_secret:
            return self._json(401, {'error': 'invalid_client'})
        if form.get('grant_type') == 'authorization_code':
            refresh_token = self.codes.pop(form.get('code'), None)
            if not refresh_token or form.get('redirect_uri') != 'https://example.test/youtube/auth/callback':
                return self._json(400, {'error': 'invalid_grant'})
            self.refresh_tokens.add(refresh_token)
        elif form.get('grant_type') == 'refresh_token':
            refresh_token = form.get('refresh_token')
            if refresh_token not in self.refresh_tokens:
                return self._json(400, {'error': 'invalid_grant', 'error_description': 'Token has been revoked.'})
        else:
            return self._json(400, {'error': 'unsupported_grant_type'})
        access_token = self._next('access-')
        self.access_tokens.add(access_token)
        body = {'access_token': access_token, 'expires_in': 3600, 'token_type': 'Bearer'}
        if form.get('grant_type') == 'authorization_code':
            body['refresh_token'] = refresh_token
        return self._json(200, body)

    def _start_upload(self, headers, query, metadata):
        if self.quota_exceeded:
            return self._json(403, error_body(403, 'quotaExceeded'))
        if query.get('uploadType') != 'resumable' or 'x-upload-content-length' not in headers:
            return self._json(400, error_body(400, 'badRequest'))
        if any(c in metadata['snippet']['title'] for c in '<>') or len(metadata['snippet']['title']) > 100:
            return self._json(400, error_body(400, 'invalidTitle'))
        url = f'https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&upload_id={self._next("session")}'
        self.sessions[url] = {'size': int(headers['x-upload-content-length']), 'received': bytearray(),
                              'metadata': metadata, 'video_id': None}
        return self._json(200, {}, {'Location': url})

    def _session(self, url, headers, data):
        session = self.sessions.get(url)
        if session is None:
            return self._json(404, error_body(404, 'notFound'))
        content_range = headers.get('content-range', '')
        status_query = re.fullmatch(r'bytes \*/(\d+)', content_range)
        chunk = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)', content_range)
        if status_query:
            return self._progress(session)
        if not chunk or int(chunk.group(3)) != session['size']:
            return self._json(400, error_body(400, 'badRequest', 'bad Content-Range'))
        start, end = int(chunk.group(1)), int(chunk.group(2))
        data = bytes(data)
        if start != len(session['received']) or end - start + 1 != len(data):
            return self._json(400, error_body(400, 'badRequest', 'chunk does not continue the upload'))
        if end + 1 != session['size'] and len(data) % CHUNK_MULTIPLE:
            return self._json(400, error_body(400, 'badRequest', 'chunk size not a multiple of 256 KiB'))
        session['received'] += data
        return self._progress(session)

    def _progress(self, session):
        received = len(session['received'])
        if received == session['size']:
            if session['video_id'] is None:
                session['video_id'] = self._next('video')
                self.videos[session['video_id']] = {
                    'metadata': session['metadata'], 'content': bytes(session['received'])}
            return self._json(200, {'id': session['video_id']})
        headers = {'Range': f'bytes=0-{received - 1}'} if received else {}
        return Response(308, {key.lower(): value for key, value in headers.items()}, b'')

    def _list_playlists(self, query):
        ids = list(self.playlists)
        start = int(query.get('pageToken', 0))
        page = ids[start:start + self.page_size]
        body = {'items': [{'id': i, 'snippet': {'title': self.playlists[i]['title']}} for i in page]}
        if start + self.page_size < len(ids):
            body['nextPageToken'] = str(start + self.page_size)
        return self._json(200, body)

    def _add_to_playlist(self, body):
        if self.quota_exceeded:
            return self._json(403, error_body(403, 'quotaExceeded'))
        playlist = self.playlists.get(body['snippet']['playlistId'])
        if playlist is None:
            return self._json(404, error_body(404, 'playlistNotFound'))
        playlist['videos'].append(body['snippet']['resourceId']['videoId'])
        return self._json(200, {'id': self._next('item')})
