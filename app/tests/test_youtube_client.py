import asyncio
from urllib.parse import parse_qs, urlparse

import pytest

from fake_youtube import CHUNK_MULTIPLE, FakeYouTube
from vodloader.youtube.auth import AccessToken, OAuthClient, consent_url, exchange_code
from vodloader.youtube.client import YouTubeAPI, upload_file
from vodloader.youtube.errors import (
    PlaylistNotFound, QuotaExceeded, SignInRequired, TransientError, YouTubeError,
)

CLIENT = OAuthClient('client-id', 'client-secret', 'https://example.test/youtube/auth/callback')
METADATA = {'snippet': {'title': 'A stream', 'description': 'About it', 'categoryId': '20'},
            'status': {'privacyStatus': 'private', 'selfDeclaredMadeForKids': False}}


async def no_sleep(seconds):
    pass


def api_for(youtube, refresh_token='refresh-1', clock=None):
    token = AccessToken(CLIENT, refresh_token, youtube.request, **({'clock': clock} if clock else {}))
    return YouTubeAPI(token, youtube.request)


@pytest.fixture
def video(tmp_path):
    path = tmp_path / 'video.mp4'
    path.write_bytes(bytes(range(256)) * 2800)        # 716,800 bytes: three chunks, the last one short
    return path


def upload(youtube, video, **kwargs):
    kwargs.setdefault('chunk_size', CHUNK_MULTIPLE)
    kwargs.setdefault('sleep', no_sleep)
    return asyncio.run(upload_file(api_for(youtube), video, METADATA, **kwargs))


# --- signing in ---

def test_consent_url_asks_for_offline_access_to_the_right_app():
    url = urlparse(consent_url(CLIENT, 'state-token'))
    query = {key: values[0] for key, values in parse_qs(url.query).items()}
    assert url.netloc == 'accounts.google.com'
    assert query['client_id'] == 'client-id'
    assert query['redirect_uri'] == 'https://example.test/youtube/auth/callback'
    assert query['state'] == 'state-token'
    assert query['response_type'] == 'code'
    assert query['access_type'] == 'offline' and query['prompt'] == 'consent'
    assert 'https://www.googleapis.com/auth/youtube' in query['scope'].split()


def test_an_authorization_code_is_exchanged_for_a_refresh_token():
    youtube = FakeYouTube()
    assert asyncio.run(exchange_code(CLIENT, 'good-code', youtube.request)) == 'refresh-1'


def test_a_bad_authorization_code_is_refused():
    with pytest.raises(YouTubeError):
        asyncio.run(exchange_code(CLIENT, 'bad-code', FakeYouTube().request))


def test_access_tokens_are_reused_until_they_are_about_to_expire():
    youtube = FakeYouTube()
    now = [0.0]
    token = AccessToken(CLIENT, 'refresh-1', youtube.request, clock=lambda: now[0])

    async def run():
        first = await token.get()
        second = await token.get()
        now[0] = 3590                                # ten seconds before the hour is up
        third = await token.get()
        return first, second, third
    first, second, third = asyncio.run(run())
    assert first == second != third
    assert youtube.count('POST', 'oauth2.googleapis.com/token') == 2


def test_a_revoked_refresh_token_means_signing_in_again():
    youtube = FakeYouTube()
    youtube.revoke('refresh-1')
    with pytest.raises(SignInRequired):
        asyncio.run(api_for(youtube).my_channel())


def test_the_signed_in_channel_is_identified():
    assert asyncio.run(api_for(FakeYouTube()).my_channel()) == ('UC123', 'My Channel')


def test_an_expired_access_token_is_replaced_and_the_call_repeated():
    youtube = FakeYouTube()

    async def run():
        api = api_for(youtube)
        await api.my_channel()
        youtube.expire_access_tokens()
        return await api.my_channel()
    assert asyncio.run(run()) == ('UC123', 'My Channel')


# --- uploading ---

def test_a_file_is_uploaded_in_chunks_with_its_metadata(video):
    youtube = FakeYouTube()
    sessions = []

    async def on_session(url):
        sessions.append(url)
    video_id = upload(youtube, video, on_session=on_session)
    assert youtube.videos[video_id]['content'] == video.read_bytes()
    assert youtube.videos[video_id]['metadata'] == METADATA
    assert len(sessions) == 1 and sessions[0] in youtube.sessions
    assert youtube.count('PUT', 'upload/youtube/v3/videos') == 3


def test_a_server_error_mid_upload_is_retried_without_resending_what_arrived(video):
    youtube = FakeYouTube()
    youtube.fail('upload_id=', status=503, times=2, method='PUT')
    video_id = upload(youtube, video)
    assert youtube.videos[video_id]['content'] == video.read_bytes()


def test_a_connection_cut_mid_chunk_resumes_from_what_the_server_kept(video):
    youtube = FakeYouTube()
    youtube.drop_connection('upload_id=', keep_bytes=1000, method='PUT')
    video_id = upload(youtube, video)
    assert youtube.videos[video_id]['content'] == video.read_bytes()


def test_an_upload_interrupted_by_a_restart_continues_in_the_same_session(video):
    youtube = FakeYouTube()
    sessions = []

    async def on_session(url):
        sessions.append(url)

    youtube.fail('upload_id=', status=503, times=99, method='PUT')
    with pytest.raises(TransientError):
        upload(youtube, video, on_session=on_session, max_retries=2)
    youtube._faults.clear()
    youtube.sessions[sessions[0]]['received'] += video.read_bytes()[:CHUNK_MULTIPLE]   # one chunk had arrived

    video_id = upload(youtube, video, session_url=sessions[0], on_session=on_session)
    assert youtube.videos[video_id]['content'] == video.read_bytes()
    assert len(sessions) == 1                          # no second session was opened
    assert youtube.count('POST', 'upload/youtube/v3/videos') == 1


def test_an_upload_that_had_already_finished_is_not_sent_again(video):
    youtube = FakeYouTube()
    sessions = []

    async def on_session(url):
        sessions.append(url)
    first = upload(youtube, video, on_session=on_session)
    puts = youtube.count('PUT', 'upload/youtube/v3/videos')
    again = upload(youtube, video, session_url=sessions[0])
    assert again == first
    assert youtube.count('PUT', 'upload/youtube/v3/videos') == puts + 1     # just the status check
    assert len(youtube.videos) == 1


def test_an_expired_session_starts_the_upload_again(video):
    youtube = FakeYouTube()
    sessions = []

    async def on_session(url):
        sessions.append(url)
    stale = 'https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&upload_id=gone'
    video_id = upload(youtube, video, session_url=stale, on_session=on_session)
    assert youtube.videos[video_id]['content'] == video.read_bytes()
    # The stale session is forgotten first, so a crash here cannot leave it stored.
    assert sessions[0] is None
    assert len(sessions) == 2 and sessions[1] != stale and sessions[1] in youtube.sessions


def test_running_out_of_quota_is_reported_as_such(video):
    youtube = FakeYouTube()
    youtube.quota_exceeded = True
    with pytest.raises(QuotaExceeded):
        upload(youtube, video)


def test_an_access_token_expiring_mid_upload_does_not_fail_it(video):
    youtube = FakeYouTube()
    youtube.fail('upload_id=', status=401, reason='authError', method='PUT')
    video_id = upload(youtube, video)
    assert youtube.videos[video_id]['content'] == video.read_bytes()


def test_a_persistent_failure_gives_up_after_the_retry_limit(video):
    youtube = FakeYouTube()
    youtube.fail('upload_id=', status=503, times=99, method='PUT')
    waits = []

    async def sleep(seconds):
        waits.append(seconds)
    with pytest.raises(TransientError):
        upload(youtube, video, max_retries=3, sleep=sleep)
    assert len(waits) == 3 and waits == sorted(waits) and waits[0] < waits[-1]


def test_a_request_youtube_rejects_is_not_retried(video):
    youtube = FakeYouTube()
    metadata = {**METADATA, 'snippet': {**METADATA['snippet'], 'title': 'bad <title>'}}
    with pytest.raises(YouTubeError) as raised:
        asyncio.run(upload_file(api_for(youtube), video, metadata, chunk_size=CHUNK_MULTIPLE, sleep=no_sleep))
    assert raised.value.reason == 'invalidTitle'
    assert not isinstance(raised.value, TransientError)
    assert youtube.count('POST', 'upload/youtube/v3/videos') == 1


def test_chunk_size_must_be_a_multiple_of_256_kib(video):
    with pytest.raises(ValueError):
        upload(FakeYouTube(), video, chunk_size=1000)


# --- playlists ---

def test_an_existing_playlist_is_found_by_name_across_pages():
    youtube = FakeYouTube()
    youtube.page_size = 2
    for title in ('one', 'two', 'three'):
        youtube.add_playlist(title)
    wanted = youtube.add_playlist('Streams')
    api = api_for(youtube)
    assert asyncio.run(api.find_playlist('Streams')) == wanted
    assert asyncio.run(api.find_playlist('Missing')) is None


def test_a_playlist_is_created_and_videos_are_added_in_order():
    youtube = FakeYouTube()

    async def run():
        api = api_for(youtube)
        playlist = await api.create_playlist('Streams', 'unlisted')
        await api.add_to_playlist(playlist, 'video-a')
        await api.add_to_playlist(playlist, 'video-b')
        return playlist
    playlist = asyncio.run(run())
    assert youtube.playlists[playlist] == {'title': 'Streams', 'privacy': 'unlisted', 'videos': ['video-a', 'video-b']}


def test_adding_to_a_deleted_playlist_says_so():
    with pytest.raises(PlaylistNotFound):
        asyncio.run(api_for(FakeYouTube()).add_to_playlist('PL-gone', 'video-a'))


def test_access_that_is_still_refused_after_a_fresh_token_means_signing_in_again():
    youtube = FakeYouTube()
    youtube.fail('/youtube/v3/channels', status=401, reason='authError', times=2)
    with pytest.raises(SignInRequired):
        asyncio.run(api_for(youtube).my_channel())
