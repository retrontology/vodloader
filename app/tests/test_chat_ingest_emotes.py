import asyncio

import pytest

from vodloader import config
from vodloader.chat import AsyncTwitchBot
from vodloader.emotes.matching import EmoteRef
from vodloader.models import Message

RAW = (
    '@badge-info=;badges=;color=#1E90FF;display-name=someone;emotes=25:0-4;first-msg=0;flags=;'
    'id=msg-1;mod=0;returning-chatter=0;room-id=42;subscriber=0;tmi-sent-ts=1767225600000;'
    'turbo=0;user-id=7;user-type= :someone!someone@someone.tmi.twitch.tv PRIVMSG #chan '
    ':Kappa that was catJAM catJAM'
)


class FakeRegistry:
    def __init__(self, names=None, error=None):
        self.names, self.error, self.asked = names or {}, error, []

    async def names_for(self, channel_id):
        self.asked.append(channel_id)
        if self.error:
            raise self.error
        return self.names


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'DB_PATH', str(tmp_path / 'db.sqlite'))


def ingest(registry):
    async def run():
        await Message.initialize()
        bot = AsyncTwitchBot(emotes=registry)
        await bot._handle_privmsg(bot._parse_irc_message(RAW))
        return await Message.get(id='msg-1')
    return asyncio.run(run())


def test_third_party_emotes_are_stored_with_the_message(db_path):
    registry = FakeRegistry({'catJAM': EmoteRef('bttv', 'b1'), 'Kappa': EmoteRef('ffz', 'f1')})
    saved = ingest(registry)
    assert registry.asked == [42]
    assert saved.emotes == '25:0-4'
    # Kappa is already a Twitch emote in this message, so only catJAM is added.
    assert saved.third_party_emotes == 'bttv:b1:15-20,22-27'


def test_message_without_third_party_emotes_stores_null(db_path):
    assert ingest(FakeRegistry()).third_party_emotes is None


def test_message_is_still_saved_when_emote_lookup_fails(db_path):
    saved = ingest(FakeRegistry(error=RuntimeError('boom')))
    assert saved.content == 'Kappa that was catJAM catJAM'
    assert saved.third_party_emotes is None


class FakeLive:
    def __init__(self):
        self.calls = []

    async def watch(self, channel_id):
        self.calls.append(('watch', channel_id))

    async def unwatch(self, channel_id):
        self.calls.append(('unwatch', channel_id))

    async def start(self):
        self.calls.append(('start',))

    async def stop(self):
        self.calls.append(('stop',))


class Channel:
    id, login = 42, 'SomeChannel'


def test_joining_and_leaving_a_channel_follows_and_unfollows_its_emote_changes():
    async def run():
        live = FakeLive()
        bot = AsyncTwitchBot(emotes=FakeRegistry(), live_emotes=live)
        await bot.join_channel(Channel())
        await bot.leave_channel(Channel())
        return live.calls
    assert asyncio.run(run()) == [('watch', 42), ('unwatch', 42)]


def test_emote_feeds_run_while_the_bot_runs():
    async def run():
        live = FakeLive()
        bot = AsyncTwitchBot(emotes=FakeRegistry(), live_emotes=live)

        async def connect_once():
            bot.running = False               # end the reconnect loop after one attempt
            return False
        bot.connect = connect_once
        await bot.start()
        started = list(live.calls)
        await bot.stop()
        return started, live.calls
    started, calls = asyncio.run(run())
    assert started == [('start',)]
    assert calls == [('start',), ('stop',)]


def test_a_broken_emote_feed_does_not_stop_the_bot_joining_a_channel():
    class BrokenLive(FakeLive):
        async def watch(self, channel_id):
            raise RuntimeError('feed down')

    async def run():
        bot = AsyncTwitchBot(emotes=FakeRegistry(), live_emotes=BrokenLive())
        await bot.join_channel(Channel())
        return bot.target_channels
    assert asyncio.run(run()) == {'#somechannel'}
