import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from fake_youtube import CHUNK_MULTIPLE, FakeYouTube
from vodloader import config as app_config
from vodloader.models import (
    ChannelConfig, TwitchChannel, TwitchStream, VideoFile, YouTubeAccount, YouTubePlaylist,
    YouTubeUpload, initialize_models,
)
from vodloader.youtube.auth import OAuthClient
from vodloader.youtube.uploader import Uploader, queue_upload, seconds_until_quota_reset

OAUTH = OAuthClient('client-id', 'client-secret', 'https://example.test/youtube/auth/callback')
NOON_PACIFIC = datetime(2026, 12, 21, 20, 0, tzinfo=timezone.utc)


class World:
    """A database with one channel that uploads to one YouTube account, and a fake YouTube."""

    def __init__(self, tmp_path):
        self.tmp_path = tmp_path
        self.youtube = FakeYouTube()
        self.now = NOON_PACIFIC
        self.uploader = Uploader(
            OAUTH, request=self.youtube.request, sleep=self._sleep, now=lambda: self.now,
            chunk_size=CHUNK_MULTIPLE, max_retries=2)

    async def _sleep(self, seconds):
        pass

    async def create(self, **config):
        await initialize_models()
        await TwitchChannel(id=1, login='somechannel', name='SomeChannel').save()
        await TwitchStream(id=10, channel=1, title='Late night speedruns', category_name='Celeste',
                           category_id=5, started_at=datetime(2026, 12, 20, 3, 0)).save()
        await ChannelConfig(id=1, **{'enable_youtube_upload': True, **config}).save()
        await YouTubeAccount(id='UC123', title='My Channel', refresh_token='refresh-1').save()

    async def video(self, video_id='v1', part=1, stream=10, channel=1, content=None, queue=True):
        path = self.tmp_path / f'{video_id}.ts'
        transcoded = self.tmp_path / f'{video_id}.mp4'
        path.write_bytes(b'original')
        transcoded.write_bytes(content if content is not None else video_id.encode() * 100_000)
        video = VideoFile(id=video_id, stream=stream, channel=channel, quality='best', path=path,
                          started_at=datetime(2026, 12, 20, 3, 0) + timedelta(hours=8 * (part - 1)),
                          ended_at=datetime(2026, 12, 20, 11, 0) + timedelta(hours=8 * (part - 1)),
                          part=part, transcode_path=transcoded)
        await video.save()
        if queue:
            self.now += timedelta(seconds=1)
            await queue_upload(video, now=lambda: self.now)
        return video

    def uploaded(self):
        """What reached YouTube, as (title, privacy) in upload order."""
        return [(video['metadata']['snippet']['title'], video['metadata']['status']['privacyStatus'])
                for video in self.youtube.videos.values()]


@pytest.fixture
def world(db_path, tmp_path, monkeypatch):
    monkeypatch.setattr(app_config, 'YOUTUBE_DEFAULT_PRIVACY', 'private', raising=False)
    monkeypatch.setattr(app_config, 'YOUTUBE_DEFAULT_PLAYLIST_NAME', '{channel} VODs', raising=False)
    return World(tmp_path)


def run(coroutine):
    return asyncio.run(coroutine)


# --- queueing ---

def test_a_finished_video_is_queued_once_when_the_channel_uploads(world):
    async def scenario():
        await world.create()
        video = await world.video()
        await queue_upload(video)
        return [upload.id for upload in await YouTubeUpload.pending()]
    assert run(scenario()) == ['v1']


def test_nothing_is_queued_for_a_channel_with_uploads_off(world):
    async def scenario():
        await world.create(enable_youtube_upload=False)
        await world.video()
        return await YouTubeUpload.pending()
    assert run(scenario()) == []


# --- a normal upload ---

def test_a_queued_video_is_uploaded_with_its_details(world):
    async def scenario():
        await world.create()
        video = await world.video()
        await world.uploader.run_once()
        return video, await YouTubeUpload.get(id='v1')
    video, upload = run(scenario())

    (video_id, on_youtube), = world.youtube.videos.items()
    assert on_youtube['content'] == video.transcode_path.read_bytes()
    assert on_youtube['metadata']['snippet']['title'] == 'Late night speedruns'
    assert 'SomeChannel' in on_youtube['metadata']['snippet']['description']
    assert 'Celeste' in on_youtube['metadata']['snippet']['description']
    assert '2026-12-20' in on_youtube['metadata']['snippet']['description']
    assert on_youtube['metadata']['status']['privacyStatus'] == 'private'
    assert (upload.status, upload.youtube_id, upload.account) == ('uploaded', video_id, 'UC123')
    assert upload.session_url is None and upload.error is None
    assert video.transcode_path.exists() and video.path.exists()      # kept unless asked otherwise


def test_templates_from_the_channel_settings_are_used(world):
    async def scenario():
        await world.create(youtube_title_template='{channel}: {title} [{category}]',
                           youtube_description_template='Recorded {date}')
        await world.video()
        await world.uploader.run_once()
    run(scenario())
    snippet = next(iter(world.youtube.videos.values()))['metadata']['snippet']
    assert snippet['title'] == 'SomeChannel: Late night speedruns [Celeste]'
    assert snippet['description'] == 'Recorded 2026-12-20'


# --- privacy ---

def test_the_app_wide_default_privacy_applies_to_channels_that_have_not_chosen(world, monkeypatch):
    monkeypatch.setattr(app_config, 'YOUTUBE_DEFAULT_PRIVACY', 'public')

    async def scenario():
        await world.create()
        await world.video()
        await world.uploader.run_once()
    run(scenario())
    assert world.uploaded() == [('Late night speedruns', 'public')]
    assert [playlist['privacy'] for playlist in world.youtube.playlists.values()] == ['public']


def test_a_channels_own_privacy_setting_wins_over_the_default(world, monkeypatch):
    monkeypatch.setattr(app_config, 'YOUTUBE_DEFAULT_PRIVACY', 'public')

    async def scenario():
        await world.create(youtube_privacy='unlisted')
        await world.video()
        await world.uploader.run_once()
    run(scenario())
    assert world.uploaded() == [('Late night speedruns', 'unlisted')]


# --- playlists ---

def test_the_default_playlist_is_created_and_reused(world):
    async def scenario():
        await world.create()
        await world.video('v1')
        await world.video('v2', stream=11)
        await TwitchStream(id=11, channel=1, title='Another stream', category_name='Celeste',
                           category_id=5, started_at=datetime(2026, 12, 21, 3, 0)).save()
        await world.uploader.run_once()
        await world.uploader.run_once()
    run(scenario())
    (playlist,) = world.youtube.playlists.values()
    assert playlist['title'] == 'SomeChannel VODs'
    assert playlist['videos'] == list(world.youtube.videos)
    assert world.youtube.count('POST', '/youtube/v3/playlists') == 1
    assert world.youtube.count('GET', '/youtube/v3/playlists') == 1     # looked up once, then remembered


def test_a_channel_can_name_its_own_playlist(world):
    async def scenario():
        await world.create(youtube_playlist_name='Speedrun archive')
        await world.video()
        await world.uploader.run_once()
    run(scenario())
    assert [playlist['title'] for playlist in world.youtube.playlists.values()] == ['Speedrun archive']


def test_a_playlist_that_already_exists_on_youtube_is_used_rather_than_duplicated(world):
    existing = world.youtube.add_playlist('SomeChannel VODs')

    async def scenario():
        await world.create()
        await world.video()
        await world.uploader.run_once()
    run(scenario())
    assert list(world.youtube.playlists) == [existing]
    assert len(world.youtube.playlists[existing]['videos']) == 1


def test_a_blank_playlist_name_means_no_playlist(world):
    async def scenario():
        await world.create(youtube_playlist_name='')
        await world.video()
        await world.uploader.run_once()
        return await YouTubeUpload.get(id='v1')
    assert run(scenario()).status == 'uploaded'
    assert world.youtube.playlists == {}


def test_a_playlist_deleted_on_youtube_is_made_again(world):
    async def scenario():
        await world.create()
        await YouTubePlaylist(id='PL-gone', account='UC123', title='SomeChannel VODs').save()
        await world.video()
        await world.uploader.run_once()
        return await YouTubePlaylist.get(account='UC123', title='SomeChannel VODs'), await YouTubeUpload.get(id='v1')
    playlist, upload = run(scenario())
    assert playlist.id != 'PL-gone'
    assert world.youtube.playlists[playlist.id]['videos'] == [upload.youtube_id]
    assert upload.status == 'uploaded'


# --- several parts ---

def test_parts_of_one_stream_are_uploaded_in_order_and_labelled(world):
    async def scenario():
        await world.create()
        await world.video('v1', part=1)
        await world.video('v2', part=2)
        for _ in range(2):
            await world.uploader.run_once()
    run(scenario())
    assert [title for title, _ in world.uploaded()] == [
        'Late night speedruns - part 1', 'Late night speedruns - part 2']
    (playlist,) = world.youtube.playlists.values()
    assert playlist['videos'] == list(world.youtube.videos)


# --- deleting local files ---

def test_local_files_are_deleted_after_upload_when_the_channel_asks_for_it(world):
    async def scenario():
        await world.create(delete_after_upload=True)
        video = await world.video()
        await world.uploader.run_once()
        return video, await VideoFile.get(id='v1'), await YouTubeUpload.get(id='v1')
    video, stored, upload = run(scenario())
    assert upload.status == 'uploaded'
    assert not video.transcode_path.exists() and not video.path.exists()
    assert stored.path is None


def test_local_files_survive_a_failed_upload_even_when_deletion_is_on(world):
    world.youtube.fail('upload/youtube/v3/videos', status=400, reason='invalidDescription', method='POST')

    async def scenario():
        await world.create(delete_after_upload=True)
        video = await world.video()
        await world.uploader.run_once()
        return video, await YouTubeUpload.get(id='v1')
    video, upload = run(scenario())
    assert upload.status == 'failed' and 'invalidDescription' in upload.error
    assert video.transcode_path.exists() and video.path.exists()


# --- quota ---

def test_quota_resets_at_midnight_pacific():
    assert seconds_until_quota_reset(NOON_PACIFIC) == pytest.approx(12 * 3600 + 300)
    summer = datetime(2026, 7, 1, 6, 59, tzinfo=timezone.utc)       # 23:59 PDT
    assert seconds_until_quota_reset(summer) == pytest.approx(60 + 300)


def test_running_out_of_quota_pauses_the_queue_until_it_resets(world):
    async def scenario():
        await world.create()
        await world.video()
        world.youtube.quota_exceeded = True
        wait = await world.uploader.run_once()
        calls = len(world.youtube.calls)
        still_waiting = await world.uploader.run_once()        # nothing is tried while paused
        assert len(world.youtube.calls) == calls
        paused = await YouTubeUpload.get(id='v1')

        world.youtube.quota_exceeded = False
        world.now += timedelta(seconds=wait + 1)
        await world.uploader.run_once()
        return wait, still_waiting, paused, await YouTubeUpload.get(id='v1')
    wait, still_waiting, paused, done = run(scenario())
    assert wait == pytest.approx(12 * 3600 + 300, abs=5) and still_waiting == pytest.approx(wait, abs=5)
    assert paused.status in ('queued', 'uploading') and 'quota' in paused.error.lower()
    assert done.status == 'uploaded' and len(world.youtube.videos) == 1


def test_quota_running_out_after_the_upload_does_not_upload_the_video_twice(world):
    async def scenario():
        await world.create()
        await world.video()
        world.youtube.fail('/youtube/v3/playlists', status=403, reason='quotaExceeded', times=5)
        wait = await world.uploader.run_once()
        waiting = await YouTubeUpload.get(id='v1')
        world.youtube._faults.clear()
        world.now += timedelta(seconds=wait + 1)
        await world.uploader.run_once()
        return waiting, await YouTubeUpload.get(id='v1')
    waiting, done = run(scenario())
    assert waiting.status == 'finishing' and waiting.youtube_id
    assert done.status == 'uploaded' and done.youtube_id == waiting.youtube_id
    assert len(world.youtube.videos) == 1
    (playlist,) = world.youtube.playlists.values()
    assert playlist['videos'] == [done.youtube_id]


# --- sign-in problems ---

def test_a_revoked_sign_in_is_flagged_and_does_not_block_other_accounts(world):
    async def scenario():
        await world.create()
        await TwitchChannel(id=2, login='other', name='Other').save()
        await TwitchStream(id=20, channel=2, title='Other stream', category_name='Chess',
                           category_id=6, started_at=datetime(2026, 12, 20, 3, 0)).save()
        await YouTubeAccount(id='UC999', title='Second', refresh_token='refresh-2').save()
        world.youtube.refresh_tokens.add('refresh-2')
        await ChannelConfig(id=1, enable_youtube_upload=True, youtube_account='UC123').save()
        await ChannelConfig(id=2, enable_youtube_upload=True, youtube_account='UC999').save()
        await world.video('v1')
        await world.video('v2', stream=20, channel=2)
        world.youtube.revoke('refresh-1')
        for _ in range(3):
            await world.uploader.run_once()
        return (await YouTubeAccount.get(id='UC123'), await YouTubeUpload.get(id='v1'),
                await YouTubeUpload.get(id='v2'))
    account, blocked, other = run(scenario())
    assert bool(account.needs_sign_in)
    assert blocked.status != 'uploaded' and blocked.status != 'failed' and 'sign' in blocked.error.lower()
    assert other.status == 'uploaded'
    assert world.uploaded() == [('Other stream', 'private')]


def test_with_no_account_chosen_and_several_signed_in_the_upload_waits(world):
    async def scenario():
        await world.create()
        await YouTubeAccount(id='UC999', title='Second', refresh_token='refresh-2').save()
        await world.video()
        idle = await world.uploader.run_once()
        return idle, await YouTubeUpload.get(id='v1')
    idle, upload = run(scenario())
    assert idle is None
    assert upload.status == 'queued' and 'account' in upload.error.lower()
    assert world.youtube.videos == {}


# --- interruptions ---

def test_an_upload_interrupted_by_a_restart_is_continued_not_restarted(world):
    async def scenario():
        await world.create()
        video = await world.video()
        world.youtube.fail('upload_id=', status=503, times=99, method='PUT')
        await world.uploader.run_once()
        interrupted = await YouTubeUpload.get(id='v1')
        world.youtube._faults.clear()
        world.youtube.sessions[interrupted.session_url]['received'] += video.transcode_path.read_bytes()[:CHUNK_MULTIPLE]

        # A new process: nothing is kept in memory, only what the database holds.
        fresh = Uploader(OAUTH, request=world.youtube.request, sleep=world._sleep, now=lambda: world.now,
                         chunk_size=CHUNK_MULTIPLE, max_retries=2)
        await fresh.run_once()
        return video, interrupted, await YouTubeUpload.get(id='v1')
    video, interrupted, done = run(scenario())
    assert interrupted.status == 'uploading' and interrupted.session_url
    assert done.status == 'uploaded'
    assert world.youtube.count('POST', 'upload/youtube/v3/videos') == 1
    assert world.youtube.videos[done.youtube_id]['content'] == video.transcode_path.read_bytes()


def test_an_upload_that_keeps_failing_is_left_for_later_not_hammered(world):
    async def scenario():
        await world.create()
        await world.video()
        world.youtube.fail('upload_id=', status=503, times=99, method='PUT')
        wait = await world.uploader.run_once()
        calls = len(world.youtube.calls)
        again = await world.uploader.run_once()
        assert len(world.youtube.calls) == calls            # not retried straight away
        world.youtube._faults.clear()
        world.now += timedelta(seconds=wait + 1)
        await world.uploader.run_once()
        return wait, again, await YouTubeUpload.get(id='v1')
    wait, again, done = run(scenario())
    assert wait > 0 and again > 0
    assert done.status == 'uploaded' and len(world.youtube.videos) == 1


def test_a_video_whose_file_is_missing_fails_and_the_next_one_goes_ahead(world):
    async def scenario():
        await world.create()
        missing = await world.video('v1')
        missing.transcode_path.unlink()
        await TwitchStream(id=11, channel=1, title='Another stream', category_name='Celeste',
                           category_id=5, started_at=datetime(2026, 12, 21, 3, 0)).save()
        await world.video('v2', stream=11)
        await world.uploader.run_once()
        await world.uploader.run_once()
        return await YouTubeUpload.get(id='v1'), await YouTubeUpload.get(id='v2')
    failed, done = run(scenario())
    assert failed.status == 'failed' and 'file' in failed.error.lower()
    assert done.status == 'uploaded'


def test_an_idle_queue_reports_nothing_to_do(world):
    async def scenario():
        await world.create()
        return await world.uploader.run_once()
    assert run(scenario()) is None


def test_the_running_queue_uploads_what_is_waiting_and_wakes_for_new_videos(world):
    async def until(condition):
        for _ in range(500):
            if await condition():
                return
            await asyncio.sleep(0.01)
        raise AssertionError('timed out')

    async def is_uploaded(video_id):
        upload = await YouTubeUpload.get(id=video_id)
        return upload is not None and upload.status == 'uploaded'

    async def scenario():
        await world.create()
        await world.video('v1')
        task = asyncio.create_task(world.uploader.run())
        await until(lambda: is_uploaded('v1'))
        await asyncio.sleep(0.05)                       # let the queue go idle
        await TwitchStream(id=11, channel=1, title='Another stream', category_name='Celeste',
                           category_id=5, started_at=datetime(2026, 12, 21, 3, 0)).save()
        await world.video('v2', stream=11)              # queueing wakes it
        await until(lambda: is_uploaded('v2'))
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    run(scenario())
    assert [title for title, _ in world.uploaded()] == ['Late night speedruns', 'Another stream']
