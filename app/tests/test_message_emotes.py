import asyncio
import sqlite3
from datetime import datetime, timezone

import pytest

from vodloader import config
from vodloader.emotes.matching import EmoteRef
from vodloader.models import Message

OLD_SCHEMA = """
    CREATE TABLE twitch_message (
        id VARCHAR(36) NOT NULL UNIQUE,
        content VARCHAR(500) DEFAULT NULL,
        channel INT UNSIGNED NOT NULL,
        display_name VARCHAR(25) NOT NULL,
        badge_info VARCHAR(256) DEFAULT NULL,
        badges VARCHAR(256) DEFAULT NULL,
        color VARCHAR(7) DEFAULT NULL,
        emotes VARCHAR(256) DEFAULT NULL,
        first_message BOOL NOT NULL DEFAULT 0,
        flags VARCHAR(256) DEFAULT NULL,
        moderator BOOL NOT NULL DEFAULT 0,
        returning_chatter BOOL NOT NULL DEFAULT 0,
        subscriber BOOL NOT NULL DEFAULT 0,
        timestamp DATETIME NOT NULL,
        turbo BOOL NOT NULL DEFAULT 0,
        user_id INT UNSIGNED NOT NULL,
        user_type VARCHAR(256) DEFAULT NULL,
        PRIMARY KEY (id)
    );
"""


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / 'db.sqlite'
    monkeypatch.setattr(config, 'DB_PATH', str(path))
    return path


def make_message(id='m1', **overrides):
    fields = dict(
        id=id, content='hi OMEGALUL', channel=42, display_name='someone',
        badge_info=None, badges=None, color='#ff0000', emotes=None,
        first_message=False, flags=None, moderator=False, returning_chatter=False,
        subscriber=False, timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
        turbo=False, user_id=7, user_type=None,
    )
    fields.update(overrides)
    return Message(**fields)


def test_parse_emotes_handles_modern_twitch_ids():
    message = make_message(emotes='emotesv2_be4d7ea567c844c28cad359422f8cf3f:0-10/25:12-16')
    assert message.parse_emotes() == {
        'emotesv2_be4d7ea567c844c28cad359422f8cf3f': [(0, 10)],
        '25': [(12, 16)],
    }


def test_message_without_emotes_parses_to_nothing():
    message = make_message()
    assert message.parse_emotes() == {}
    assert message.parse_third_party_emotes() == {}


def test_third_party_emotes_are_saved_and_loaded(db_path):
    async def run():
        await Message.initialize()
        await make_message(third_party_emotes='bttv:abc:3-10').save()
        return await Message.get(id='m1')
    loaded = asyncio.run(run())
    assert loaded.third_party_emotes == 'bttv:abc:3-10'
    assert loaded.parse_third_party_emotes() == {EmoteRef('bttv', 'abc'): [(3, 10)]}


def test_existing_table_gains_the_column_and_keeps_its_rows(db_path):
    connection = sqlite3.connect(db_path)
    connection.execute(OLD_SCHEMA)
    connection.execute(
        "INSERT INTO twitch_message (id, content, channel, display_name, emotes, timestamp, user_id) "
        "VALUES ('old', 'Kappa', 42, 'someone', '25:0-4', '2026-01-01 00:00:00', 7)"
    )
    connection.commit()
    connection.close()

    async def run():
        await Message.initialize()
        await Message.initialize()  # running the migration twice must be harmless
        await make_message(id='new', third_party_emotes='7tv:xyz:3-10').save()
        return await Message.get(id='old'), await Message.get(id='new')
    old, new = asyncio.run(run())
    assert old.emotes == '25:0-4'
    assert old.third_party_emotes is None
    assert new.third_party_emotes == '7tv:xyz:3-10'
