import asyncio
from datetime import datetime, timezone

import pytest

from vodloader import config
from vodloader.emotes.matching import EmoteRef
from vodloader.models import Message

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
