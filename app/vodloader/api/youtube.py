"""
YouTube upload API endpoints: signing a YouTube channel in, per-channel
upload settings, and the upload queue.
"""

import logging
import secrets
import time
from typing import Any, Dict, Optional, Tuple

from quart import Blueprint, request

from vodloader import config as app_config
from vodloader.models import ChannelConfig, TwitchChannel, VideoFile, YouTubeAccount, YouTubeUpload
from vodloader.youtube.auth import AccessToken, client_from_config, consent_url, exchange_code
from vodloader.youtube.client import YouTubeAPI
from vodloader.youtube.errors import YouTubeError
from vodloader.youtube.http import request as http_request
from vodloader.youtube.metadata import (
    DEFAULT_DESCRIPTION, DEFAULT_TITLE, MAX_DESCRIPTION, TemplateError, check_template,
)
from vodloader.youtube.uploader import PRIVACY_OPTIONS, default_privacy, requeue_upload, wake

from .auth import require_auth
from .utils import parse_json_body
from .constants import STATUS_SUCCESS, STATUS_ERROR, HTTP_OK, HTTP_BAD_REQUEST, HTTP_NOT_FOUND

logger = logging.getLogger('vodloader.api.youtube')

youtube_bp = Blueprint('youtube', __name__)

STATE_LIFETIME = 600
# Sign-ins that have been started: state -> when it stops being accepted.
# Google sends the browser back without the API key, so the state it carries
# is what proves the sign-in was started by someone who has the key.
_states: Dict[str, float] = {}


def _error(message: str, status: int = HTTP_BAD_REQUEST) -> Tuple[dict, int]:
    return {"status": STATUS_ERROR, "message": message}, status


NOT_CONFIGURED = 'YouTube is not set up: YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET and YOUTUBE_REDIRECT_URI must be set'


# --- signing in ---

@youtube_bp.route("/youtube/auth/url", methods=['GET'])
@require_auth
async def auth_url():
    """Get the Google link where a YouTube channel's owner allows uploads to it"""
    client = client_from_config()
    if not client:
        return _error(NOT_CONFIGURED)

    now = time.monotonic()
    for state in [state for state, expires in _states.items() if expires <= now]:
        del _states[state]
    state = secrets.token_urlsafe(32)
    _states[state] = now + STATE_LIFETIME
    return {
        "status": STATUS_SUCCESS,
        "url": consent_url(client, state),
        "message": f"Open the URL in a browser within {STATE_LIFETIME // 60} minutes and sign in",
    }, HTTP_OK


@youtube_bp.route("/youtube/auth/callback", methods=['GET'])
async def auth_callback():
    """Where Google sends the browser after the consent page"""
    client = client_from_config()
    if not client:
        return _error(NOT_CONFIGURED)

    expires = _states.pop(request.args.get('state', ''), None)
    if expires is None or expires <= time.monotonic():
        return _error('This sign-in link is not valid or has expired. Request a new one.')
    if request.args.get('error'):
        return _error(f"Google did not grant access: {request.args['error']}")
    code = request.args.get('code')
    if not code:
        return _error('Google sent no authorization code')

    try:
        refresh_token = await exchange_code(client, code, http_request)
        channel_id, title = await YouTubeAPI(
            AccessToken(client, refresh_token, http_request), http_request).my_channel()
    except YouTubeError as e:
        logger.error(f'YouTube sign-in failed: {e}')
        return _error(f'Sign-in failed: {e}')

    await YouTubeAccount(id=channel_id, title=title, refresh_token=refresh_token, needs_sign_in=False).save()
    logger.info(f'YouTube channel "{title}" ({channel_id}) signed in')
    wake()
    return {
        "status": STATUS_SUCCESS,
        "message": f'Signed in to YouTube channel "{title}". You can close this page.',
        "account": {"id": channel_id, "title": title},
    }, HTTP_OK


@youtube_bp.route("/youtube/accounts", methods=['GET'])
@require_auth
async def list_accounts():
    """List the YouTube channels that have signed in"""
    accounts = await YouTubeAccount.all() or []
    return {
        "status": STATUS_SUCCESS,
        "accounts": [
            {"id": account.id, "title": account.title, "needs_sign_in": bool(account.needs_sign_in)}
            for account in accounts
        ],
    }, HTTP_OK


# --- the queue ---

def _text(value: Any) -> Optional[str]:
    return None if value is None else str(value)


@youtube_bp.route("/youtube/uploads", methods=['GET'])
@require_auth
async def list_uploads():
    """List uploads, newest first"""
    uploads = list(await YouTubeUpload.all(order_by='queued_at') or [])
    uploads.reverse()
    return {
        "status": STATUS_SUCCESS,
        "uploads": [
            {
                "video": upload.id,
                "status": upload.status,
                "youtube_id": upload.youtube_id,
                "url": f'https://www.youtube.com/watch?v={upload.youtube_id}' if upload.youtube_id else None,
                "account": upload.account,
                "error": upload.error,
                "queued_at": _text(upload.queued_at),
                "uploaded_at": _text(upload.uploaded_at),
            }
            for upload in uploads
        ],
    }, HTTP_OK


@youtube_bp.route("/youtube/uploads/<video_id>", methods=['POST'])
@require_auth
async def queue_video(video_id: str):
    """Queue a video for upload, or queue a failed upload again"""
    video = await VideoFile.get(id=video_id)
    if not video:
        return _error('Video does not exist in database', HTTP_NOT_FOUND)
    if not video.transcode_path:
        return _error('Video has not finished processing yet')
    upload = await requeue_upload(video_id)
    return {"status": STATUS_SUCCESS, "message": f"Upload is {upload.status}", "upload_status": upload.status}, HTTP_OK


# --- per-channel settings ---

# API field name -> ChannelConfig attribute
FIELDS = {
    'enable_youtube_upload': 'enable_youtube_upload',
    'account': 'youtube_account',
    'title_template': 'youtube_title_template',
    'description_template': 'youtube_description_template',
    'privacy': 'youtube_privacy',
    'playlist_name': 'youtube_playlist_name',
    'delete_after_upload': 'delete_after_upload',
}
BOOLEAN_FIELDS = ('enable_youtube_upload', 'delete_after_upload')
MAX_LENGTHS = {'title_template': 255, 'description_template': MAX_DESCRIPTION, 'playlist_name': 150}


async def validate_youtube_config(data: dict) -> Optional[str]:
    """Returns what is wrong with the settings, or None if they are fine."""
    if not isinstance(data, dict) or not data:
        return 'No configuration parameters provided'
    for field, value in data.items():
        if field not in FIELDS:
            return f'Unknown configuration field: {field}'
        if field in BOOLEAN_FIELDS:
            if not isinstance(value, bool):
                return f'{field} must be a boolean'
            continue
        if value is None:
            continue                            # back to the default
        if not isinstance(value, str):
            return f'{field} must be a string or null'
        if field in MAX_LENGTHS and len(value) > MAX_LENGTHS[field]:
            return f'{field} must be at most {MAX_LENGTHS[field]} characters'
        if field == 'privacy' and value not in PRIVACY_OPTIONS:
            return f"privacy must be one of: {', '.join(PRIVACY_OPTIONS)}, or null for the default"
        if field in ('title_template', 'description_template'):
            try:
                check_template(value)
            except TemplateError as e:
                return f'{field}: {e}'
        if field == 'account' and not await YouTubeAccount.get(id=value):
            return f'No signed-in YouTube account has the ID {value}'
    return None


def _config_response(channel: TwitchChannel, config: ChannelConfig) -> dict:
    stored = {
        field: (bool(getattr(config, attribute)) if field in BOOLEAN_FIELDS else getattr(config, attribute))
        for field, attribute in FIELDS.items()
    }
    playlist = config.youtube_playlist_name
    if playlist is None:
        playlist = app_config.YOUTUBE_DEFAULT_PLAYLIST_NAME or ''
    return {
        "status": STATUS_SUCCESS,
        # What is stored; null means "use the default".
        "config": stored,
        # What an upload would use right now.
        "effective": {
            "privacy": config.youtube_privacy or default_privacy(),
            "playlist_name": playlist.replace('{channel}', channel.name).strip() or None,
            "title_template": config.youtube_title_template or DEFAULT_TITLE,
            "description_template": config.youtube_description_template or DEFAULT_DESCRIPTION,
        },
    }


@youtube_bp.route("/channels/<channel_name>/config/youtube", methods=['GET'])
@require_auth
async def get_youtube_config(channel_name: str):
    """Get YouTube upload configuration for a channel"""
    channel = await TwitchChannel.get(login=channel_name.lower())
    if not channel:
        return _error('Channel does not exist in database', HTTP_NOT_FOUND)
    return _config_response(channel, await channel.get_config()), HTTP_OK


@youtube_bp.route("/channels/<channel_name>/config/youtube", methods=['PUT'])
@require_auth
async def update_youtube_config(channel_name: str):
    """Update YouTube upload configuration for a channel"""
    channel = await TwitchChannel.get(login=channel_name.lower())
    if not channel:
        return _error('Channel does not exist in database', HTTP_NOT_FOUND)

    data, error_response, status_code = await parse_json_body(required=True)
    if error_response:
        return error_response, status_code
    problem = await validate_youtube_config(data)
    if problem:
        return _error(problem)

    config = await channel.get_config()
    for field, value in data.items():
        setattr(config, FIELDS[field], value)
    await config.save()
    wake()

    response = _config_response(channel, config)
    response["message"] = f"Updated {', '.join(data)}"
    response["updated_fields"] = list(data)
    return response, HTTP_OK
