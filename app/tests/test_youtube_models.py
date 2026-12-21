import asyncio
import sqlite3
from datetime import datetime, timezone

from vodloader.migrations import run_migrations
from vodloader.models import (
    ChannelConfig, YouTubeAccount, YouTubePlaylist, YouTubeUpload, initialize_models,
)
from test_model_loading import OLD_CONFIG_TABLE, execute


def columns(db_path, table):
    connection = sqlite3.connect(db_path)
    try:
        return [row[1] for row in connection.execute(f'PRAGMA table_info({table})')]
    finally:
        connection.close()


def tables(db_path):
    connection = sqlite3.connect(db_path)
    try:
        return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        connection.close()


YOUTUBE_COLUMNS = [
    'enable_youtube_upload', 'youtube_account', 'youtube_title_template', 'youtube_description_template',
    'youtube_privacy', 'youtube_playlist_name', 'delete_after_upload',
]


def test_an_existing_channel_config_table_gains_the_upload_settings(db_path):
    execute(db_path, OLD_CONFIG_TABLE)
    execute(db_path, "INSERT INTO channel_config (id, quality, delete_original_video) VALUES (1, 'best', 0)")
    asyncio.run(initialize_models())
    assert columns(db_path, 'channel_config')[-len(YOUTUBE_COLUMNS):] == YOUTUBE_COLUMNS

    config = asyncio.run(ChannelConfig.get(id=1))
    assert not config.enable_youtube_upload
    assert not config.delete_after_upload
    assert config.youtube_account is None
    assert config.youtube_privacy is None


def test_a_new_database_has_the_same_channel_config_columns(db_path):
    asyncio.run(initialize_models())
    assert columns(db_path, 'channel_config')[-len(YOUTUBE_COLUMNS):] == YOUTUBE_COLUMNS
    assert asyncio.run(run_migrations()) == []


def test_upload_settings_are_saved_and_loaded(db_path):
    async def run():
        await initialize_models()
        await ChannelConfig(id=1, enable_youtube_upload=True, youtube_account='UC123',
                            youtube_title_template='{title} | {date}', youtube_privacy='unlisted',
                            youtube_playlist_name='Streams', delete_after_upload=True).save()
        return await ChannelConfig.get(id=1)
    config = asyncio.run(run())
    assert bool(config.enable_youtube_upload) and bool(config.delete_after_upload)
    assert (config.youtube_account, config.youtube_title_template) == ('UC123', '{title} | {date}')
    assert (config.youtube_privacy, config.youtube_playlist_name) == ('unlisted', 'Streams')


def test_the_unused_youtube_video_table_is_dropped_when_empty(db_path):
    execute(db_path, 'CREATE TABLE youtube_video (id VARCHAR(12), video VARCHAR(36), uploaded BOOL)')
    asyncio.run(initialize_models())
    assert 'youtube_video' not in tables(db_path)


def test_a_youtube_video_table_with_rows_is_left_alone(db_path):
    execute(db_path, 'CREATE TABLE youtube_video (id VARCHAR(12), video VARCHAR(36), uploaded BOOL)')
    execute(db_path, "INSERT INTO youtube_video VALUES ('abc', 'v1', 1)")
    asyncio.run(initialize_models())
    assert 'youtube_video' in tables(db_path)


def test_accounts_uploads_and_playlists_round_trip(db_path):
    async def run():
        await initialize_models()
        await YouTubeAccount(id='UC123', title='My Channel', refresh_token='refresh').save()
        await YouTubeUpload(id='v1', queued_at=datetime(2026, 1, 2, tzinfo=timezone.utc)).save()
        await YouTubePlaylist(id='PL1', account='UC123', title='Streams').save()
        return (await YouTubeAccount.get(id='UC123'), await YouTubeUpload.get(id='v1'),
                await YouTubePlaylist.get(account='UC123', title='Streams'))
    account, upload, playlist = asyncio.run(run())
    assert (account.title, account.refresh_token, bool(account.needs_sign_in)) == ('My Channel', 'refresh', False)
    assert (upload.status, upload.youtube_id, upload.session_url) == ('queued', None, None)
    assert playlist.id == 'PL1'


def test_pending_uploads_come_back_oldest_first_and_skip_finished_ones(db_path):
    async def run():
        await initialize_models()
        await YouTubeUpload(id='new', queued_at=datetime(2026, 1, 3)).save()
        await YouTubeUpload(id='old', queued_at=datetime(2026, 1, 1)).save()
        await YouTubeUpload(id='resuming', status='uploading', queued_at=datetime(2026, 1, 2)).save()
        await YouTubeUpload(id='done', status='uploaded', queued_at=datetime(2025, 1, 1)).save()
        await YouTubeUpload(id='broken', status='failed', queued_at=datetime(2025, 1, 1)).save()
        return [upload.id for upload in await YouTubeUpload.pending()]
    assert asyncio.run(run()) == ['old', 'resuming', 'new']


def test_a_playlist_can_be_forgotten(db_path):
    async def run():
        await initialize_models()
        playlist = YouTubePlaylist(id='PL1', account='UC123', title='Streams')
        await playlist.save()
        await playlist.delete()
        return await YouTubePlaylist.get(id='PL1')
    assert asyncio.run(run()) is None
