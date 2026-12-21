import asyncio
from datetime import datetime
from urllib.parse import parse_qs, urlparse

import pytest

from fake_youtube import FakeYouTube
from vodloader import config as app_config
from vodloader.models import (
    ChannelConfig, TwitchChannel, VideoFile, YouTubeAccount, YouTubeUpload, initialize_models,
)

KEY = {'secret': 'api-key'}
CONFIG_URL = '/channels/somechannel/config/youtube'


@pytest.fixture
def youtube(db_path, monkeypatch):
    monkeypatch.setattr(app_config, 'API_KEY', 'api-key')
    monkeypatch.setattr(app_config, 'YOUTUBE_CLIENT_ID', 'client-id', raising=False)
    monkeypatch.setattr(app_config, 'YOUTUBE_CLIENT_SECRET', 'client-secret', raising=False)
    monkeypatch.setattr(app_config, 'YOUTUBE_REDIRECT_URI', 'https://example.test/youtube/auth/callback', raising=False)
    monkeypatch.setattr(app_config, 'YOUTUBE_DEFAULT_PRIVACY', 'private', raising=False)
    monkeypatch.setattr(app_config, 'YOUTUBE_DEFAULT_PLAYLIST_NAME', '{channel} VODs', raising=False)
    from vodloader.api import youtube as youtube_api
    fake = FakeYouTube()
    monkeypatch.setattr(youtube_api, 'http_request', fake.request)
    youtube_api._states.clear()
    return fake


def session(scenario):
    """Run a scenario against the API with a channel already in the database."""
    async def run():
        from vodloader.api import create_api
        await initialize_models()
        await TwitchChannel(id=1, login='somechannel', name='SomeChannel').save()
        return await scenario(create_api().test_client())
    return asyncio.run(run())


async def body(response):
    return response.status_code, await response.get_json()


# --- channel settings ---

def test_settings_need_the_api_key(youtube):
    async def scenario(client):
        return (await client.get(CONFIG_URL)).status_code, (await client.put(CONFIG_URL, json={})).status_code
    assert session(scenario) == (403, 403)


def test_a_channel_starts_with_uploads_off_and_the_app_wide_defaults(youtube):
    async def scenario(client):
        return await body(await client.get(CONFIG_URL, headers=KEY))
    status, data = session(scenario)
    assert status == 200
    assert data['config'] == {
        'enable_youtube_upload': False, 'account': None, 'title_template': None,
        'description_template': None, 'privacy': None, 'playlist_name': None, 'delete_after_upload': False,
    }
    assert data['effective']['privacy'] == 'private'
    assert data['effective']['playlist_name'] == 'SomeChannel VODs'
    assert data['effective']['title_template'] == '{title}'
    assert 'twitch.tv/{channel}' in data['effective']['description_template']


def test_settings_are_saved(youtube):
    async def scenario(client):
        await YouTubeAccount(id='UC123', title='My Channel', refresh_token='r').save()
        put = await body(await client.put(CONFIG_URL, headers=KEY, json={
            'enable_youtube_upload': True, 'account': 'UC123', 'title_template': '{title} | {date}',
            'privacy': 'public', 'playlist_name': 'Archive', 'delete_after_upload': True}))
        return put, await body(await client.get(CONFIG_URL, headers=KEY)), await ChannelConfig.get(id=1)
    put, (_, data), stored = session(scenario)
    assert put[0] == 200
    assert data['config']['enable_youtube_upload'] is True and data['config']['delete_after_upload'] is True
    assert data['effective']['privacy'] == 'public' and data['effective']['playlist_name'] == 'Archive'
    assert (stored.youtube_account, stored.youtube_title_template) == ('UC123', '{title} | {date}')


def test_a_setting_put_back_to_null_follows_the_default_again(youtube):
    async def scenario(client):
        await client.put(CONFIG_URL, headers=KEY, json={'privacy': 'public', 'playlist_name': 'Archive'})
        await client.put(CONFIG_URL, headers=KEY, json={'privacy': None, 'playlist_name': None})
        return await body(await client.get(CONFIG_URL, headers=KEY))
    _, data = session(scenario)
    assert data['config']['privacy'] is None
    assert data['effective']['privacy'] == 'private' and data['effective']['playlist_name'] == 'SomeChannel VODs'


@pytest.mark.parametrize('bad', [
    {'privacy': 'secret'},
    {'title_template': '{title} {game}'},
    {'description_template': '{oops'},
    {'title_template': 'x' * 300},
    {'playlist_name': 'x' * 151},
    {'enable_youtube_upload': 'yes'},
    {'delete_after_upload': 1},
    {'account': 'UC-not-signed-in'},
    {'colour': 'blue'},
    {},
])
def test_bad_settings_are_refused_and_nothing_is_saved(youtube, bad):
    async def scenario(client):
        response = await client.put(CONFIG_URL, headers=KEY, json={'privacy': 'unlisted', **bad} if bad else {})
        return response.status_code, await ChannelConfig.get(id=1)
    status, stored = session(scenario)
    assert status == 400
    assert stored is None or stored.youtube_privacy is None


def test_settings_for_an_unknown_channel_are_not_found(youtube):
    async def scenario(client):
        return (await client.get('/channels/nobody/config/youtube', headers=KEY)).status_code
    assert session(scenario) == 404


# --- signing in ---

def test_the_sign_in_link_needs_the_api_key_and_leads_to_google(youtube):
    async def scenario(client):
        refused = (await client.get('/youtube/auth/url')).status_code
        return refused, await body(await client.get('/youtube/auth/url', headers=KEY))
    refused, (status, data) = session(scenario)
    assert refused == 403 and status == 200
    url = urlparse(data['url'])
    assert url.netloc == 'accounts.google.com'
    assert parse_qs(url.query)['client_id'] == ['client-id']
    assert len(parse_qs(url.query)['state'][0]) >= 32


def test_the_sign_in_link_explains_when_youtube_is_not_set_up(youtube, monkeypatch):
    monkeypatch.setattr(app_config, 'YOUTUBE_CLIENT_ID', None)

    async def scenario(client):
        return await body(await client.get('/youtube/auth/url', headers=KEY))
    status, data = session(scenario)
    assert status == 400 and 'YOUTUBE_CLIENT_ID' in data['message']


async def sign_in(client, code='good-code'):
    _, data = await body(await client.get('/youtube/auth/url', headers=KEY))
    state = parse_qs(urlparse(data['url']).query)['state'][0]
    return state, await client.get(f'/youtube/auth/callback?state={state}&code={code}')


def test_coming_back_from_google_saves_the_youtube_account(youtube):
    async def scenario(client):
        _, response = await sign_in(client)
        return await body(response), await YouTubeAccount.get(id='UC123')
    (status, data), account = session(scenario)
    assert status == 200 and 'My Channel' in data['message']
    assert (account.title, account.refresh_token) == ('My Channel', 'refresh-1')


def test_the_callback_needs_a_state_this_app_issued_and_accepts_it_once(youtube):
    async def scenario(client):
        forged = await client.get('/youtube/auth/callback?state=made-up&code=good-code')
        nothing_saved = await YouTubeAccount.get(id='UC123')
        state, first = await sign_in(client)
        youtube.codes['another-code'] = 'refresh-2'
        replay = await client.get(f'/youtube/auth/callback?state={state}&code=another-code')
        return forged.status_code, nothing_saved, first.status_code, replay.status_code, await YouTubeAccount.get(id='UC123')
    forged, nothing_saved, first, replay, account = session(scenario)
    assert forged == 400 and nothing_saved is None
    assert first == 200 and replay == 400
    assert account.refresh_token == 'refresh-1'


def test_declining_at_google_or_a_bad_code_saves_nothing(youtube):
    async def scenario(client):
        _, data = await body(await client.get('/youtube/auth/url', headers=KEY))
        state = parse_qs(urlparse(data['url']).query)['state'][0]
        declined = await client.get(f'/youtube/auth/callback?state={state}&error=access_denied')
        _, bad_code = await sign_in(client, code='wrong')
        return declined.status_code, bad_code.status_code, await YouTubeAccount.get(id='UC123')
    assert session(scenario) == (400, 400, None)


def test_signing_in_again_clears_the_needs_sign_in_flag(youtube):
    async def scenario(client):
        await YouTubeAccount(id='UC123', title='Old name', refresh_token='stale', needs_sign_in=True).save()
        await sign_in(client)
        return await YouTubeAccount.get(id='UC123')
    account = session(scenario)
    assert not account.needs_sign_in and account.refresh_token == 'refresh-1' and account.title == 'My Channel'


def test_accounts_are_listed_without_their_tokens(youtube):
    async def scenario(client):
        await YouTubeAccount(id='UC123', title='My Channel', refresh_token='very-secret', needs_sign_in=True).save()
        refused = (await client.get('/youtube/accounts')).status_code
        response = await client.get('/youtube/accounts', headers=KEY)
        return refused, await response.get_json(), await response.get_data(as_text=True)
    refused, data, raw = session(scenario)
    assert refused == 403
    assert data['accounts'] == [{'id': 'UC123', 'title': 'My Channel', 'needs_sign_in': True}]
    assert 'very-secret' not in raw


# --- the queue ---

async def add_video(video_id='v1'):
    await VideoFile(id=video_id, stream=10, channel=1, quality='best', path='/videos/a.ts',
                    started_at=datetime(2026, 12, 20), ended_at=datetime(2026, 12, 20, 2),
                    transcode_path='/videos/a.mp4').save()


def test_uploads_are_listed_with_their_state(youtube):
    async def scenario(client):
        await add_video()
        await YouTubeUpload(id='v1', status='uploaded', youtube_id='abc123', account='UC123').save()
        refused = (await client.get('/youtube/uploads')).status_code
        return refused, await body(await client.get('/youtube/uploads', headers=KEY))
    refused, (status, data) = session(scenario)
    assert refused == 403 and status == 200
    (upload,) = data['uploads']
    assert upload['video'] == 'v1' and upload['status'] == 'uploaded'
    assert upload['url'] == 'https://www.youtube.com/watch?v=abc123'


def test_a_video_can_be_queued_by_hand_even_if_its_channel_does_not_upload(youtube):
    async def scenario(client):
        await add_video()
        refused = (await client.post('/youtube/uploads/v1')).status_code
        response = await client.post('/youtube/uploads/v1', headers=KEY)
        return refused, response.status_code, await YouTubeUpload.get(id='v1')
    refused, status, upload = session(scenario)
    assert refused == 403 and status == 200
    assert upload.status == 'queued'


def test_a_failed_upload_can_be_queued_again(youtube):
    async def scenario(client):
        await add_video()
        await YouTubeUpload(id='v1', status='failed', error='boom').save()
        await client.post('/youtube/uploads/v1', headers=KEY)
        return await YouTubeUpload.get(id='v1')
    upload = session(scenario)
    assert upload.status == 'queued' and upload.error is None


def test_queueing_an_unknown_or_unfinished_video_is_refused(youtube):
    async def scenario(client):
        await VideoFile(id='raw', stream=10, channel=1, quality='best', path='/videos/b.ts',
                        started_at=datetime(2026, 12, 20)).save()
        unknown = await client.post('/youtube/uploads/nope', headers=KEY)
        unfinished = await client.post('/youtube/uploads/raw', headers=KEY)
        return unknown.status_code, unfinished.status_code, await YouTubeUpload.get(id='raw')
    assert session(scenario) == (404, 400, None)
