"""Signing in to Google: the consent link, and turning its result into access tokens."""

import asyncio
import time
from dataclasses import dataclass
from typing import Callable, Optional
from urllib.parse import urlencode

from .errors import SignInRequired, TransientError, YouTubeError
from .http import NetworkError, Request, request as default_request

AUTH_URL = 'https://accounts.google.com/o/oauth2/v2/auth'
TOKEN_URL = 'https://oauth2.googleapis.com/token'
# Uploading videos, and creating and filling playlists.
SCOPES = (
    'https://www.googleapis.com/auth/youtube.upload',
    'https://www.googleapis.com/auth/youtube',
)


@dataclass(frozen=True)
class OAuthClient:
    """The OAuth client created for this app in the Google Cloud console."""
    client_id: str
    client_secret: str
    redirect_uri: str


def client_from_config() -> Optional[OAuthClient]:
    """The OAuth client named in the environment settings, or None if YouTube is not set up."""
    from vodloader import config

    if config.YOUTUBE_CLIENT_ID and config.YOUTUBE_CLIENT_SECRET and config.YOUTUBE_REDIRECT_URI:
        return OAuthClient(config.YOUTUBE_CLIENT_ID, config.YOUTUBE_CLIENT_SECRET, config.YOUTUBE_REDIRECT_URI)
    return None


def consent_url(client: OAuthClient, state: str) -> str:
    """The Google page where the owner of a YouTube channel allows uploads to it."""
    return AUTH_URL + '?' + urlencode({
        'client_id': client.client_id,
        'redirect_uri': client.redirect_uri,
        'response_type': 'code',
        'scope': ' '.join(SCOPES),
        'state': state,
        # Both are needed for Google to hand out a refresh token every time.
        'access_type': 'offline',
        'prompt': 'consent',
    })


async def _token_request(client: OAuthClient, request: Request, **form: str) -> dict:
    try:
        response = await request('POST', TOKEN_URL, data={
            'client_id': client.client_id, 'client_secret': client.client_secret, **form})
    except NetworkError as e:
        raise TransientError(f'Could not reach Google: {e}') from e
    body = response.json()
    if response.status == 200:
        return body
    reason = body.get('error') if isinstance(body, dict) else None
    detail = (body.get('error_description') if isinstance(body, dict) else None) or reason or 'no details'
    if response.status >= 500:
        raise TransientError(f'Google token service error: {detail}', response.status, reason)
    if reason == 'invalid_grant':
        raise SignInRequired(f'Google rejected the sign-in: {detail}', response.status, reason)
    raise YouTubeError(f'Google refused the token request: {detail}', response.status, reason)


async def exchange_code(client: OAuthClient, code: str, request: Request = default_request) -> str:
    """Turn the code Google sends back after consent into a refresh token."""
    try:
        tokens = await _token_request(
            client, request, grant_type='authorization_code', code=code, redirect_uri=client.redirect_uri)
    except SignInRequired as e:
        raise YouTubeError(str(e), e.status, e.reason) from e
    if not tokens.get('refresh_token'):
        raise YouTubeError('Google did not return a refresh token')
    return tokens['refresh_token']


class AccessToken:
    """Short-lived access tokens for one account, renewed from its refresh token as needed."""

    def __init__(
        self,
        client: OAuthClient,
        refresh_token: str,
        request: Request = default_request,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._refresh_token = refresh_token
        self._request = request
        self._clock = clock
        self._token: Optional[str] = None
        self._expires_at = 0.0
        self._lock = asyncio.Lock()

    async def get(self) -> str:
        """Raises SignInRequired when Google no longer accepts the refresh token."""
        async with self._lock:
            if self._token is None or self._clock() >= self._expires_at - 60:
                tokens = await _token_request(
                    self._client, self._request, grant_type='refresh_token', refresh_token=self._refresh_token)
                self._token = tokens['access_token']
                self._expires_at = self._clock() + float(tokens.get('expires_in', 3600))
            return self._token

    def invalidate(self) -> None:
        """Forget the current access token, after the API rejected it."""
        self._token = None
