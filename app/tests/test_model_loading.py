import asyncio
import sqlite3
from datetime import datetime

from vodloader.models import ChannelConfig, TwitchChannel, VideoFile, initialize_models

# The column order of a channel_config table that gained enable_chat_overlay
# from the old ad hoc ALTER TABLE: it ends up after keep_chat_overlay.
OLD_CONFIG_TABLE = """
    CREATE TABLE channel_config (
        id INT UNSIGNED NOT NULL UNIQUE,
        quality VARCHAR(8) NOT NULL DEFAULT 'best',
        delete_original_video BOOL NOT NULL,
        chat_font_family VARCHAR(100) DEFAULT NULL,
        chat_font_size INT DEFAULT NULL,
        chat_font_style VARCHAR(20) DEFAULT NULL,
        chat_font_weight VARCHAR(20) DEFAULT NULL,
        chat_text_color VARCHAR(7) DEFAULT NULL,
        chat_text_shadow_color VARCHAR(7) DEFAULT NULL,
        chat_text_shadow_size INT DEFAULT NULL,
        chat_overlay_width INT DEFAULT NULL,
        chat_overlay_height INT DEFAULT NULL,
        chat_position VARCHAR(20) DEFAULT NULL,
        chat_padding INT DEFAULT NULL,
        chat_message_duration FLOAT DEFAULT NULL,
        keep_chat_overlay BOOL DEFAULT TRUE,
        enable_chat_overlay BOOL DEFAULT FALSE,
        PRIMARY KEY (id)
    );
"""


def execute(db_path, sql, values=()):
    connection = sqlite3.connect(db_path)
    connection.execute(sql, values)
    connection.commit()
    connection.close()


def test_rows_are_loaded_by_column_name_not_position(db_path):
    execute(db_path, OLD_CONFIG_TABLE)
    execute(db_path,
            'INSERT INTO channel_config (id, quality, delete_original_video, keep_chat_overlay, enable_chat_overlay) '
            'VALUES (1, ?, 0, 0, 1)', ('best',))
    config = asyncio.run(ChannelConfig.get(id=1))
    assert bool(config.enable_chat_overlay) is True
    assert bool(config.keep_chat_overlay) is False


def test_get_many_and_all_load_by_column_name_too(db_path):
    execute(db_path, OLD_CONFIG_TABLE)
    execute(db_path,
            'INSERT INTO channel_config (id, quality, delete_original_video, keep_chat_overlay, enable_chat_overlay) '
            'VALUES (1, ?, 0, 0, 1)', ('best',))

    async def run():
        many = list(await ChannelConfig.get_many(id=1))
        everything = list(await ChannelConfig.all())
        return many[0], everything[0]
    for config in asyncio.run(run()):
        assert bool(config.enable_chat_overlay) is True
        assert bool(config.keep_chat_overlay) is False


def test_a_video_whose_original_file_was_deleted_can_be_loaded(db_path):
    async def run():
        await initialize_models()
        video = VideoFile(id='v1', stream=1, channel=1, quality='best', path='/videos/a.ts',
                          started_at=datetime(2026, 1, 1), ended_at=datetime(2026, 1, 1, 2),
                          transcode_path='/videos/a.mp4')
        video.path = None                      # what remove_original() does
        await video.save()
        return await VideoFile.get(id='v1')
    video = asyncio.run(run())
    assert video.path is None
    assert video.transcode_path.name == 'a.mp4'


def test_a_channel_returns_its_saved_config(db_path):
    async def run():
        await initialize_models()
        channel = TwitchChannel(id=7, login='somechannel', name='SomeChannel')
        await channel.save()
        await ChannelConfig(id=7, quality='720p').save()
        return await channel.get_config()
    assert asyncio.run(run()).quality == '720p'


def test_a_channel_without_a_saved_config_gets_the_defaults(db_path):
    async def run():
        await initialize_models()
        channel = TwitchChannel(id=7, login='somechannel', name='SomeChannel')
        await channel.save()
        return await channel.get_config()
    config = asyncio.run(run())
    assert config.id == 7
    assert config.quality == 'best'
