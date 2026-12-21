import asyncio
from contextlib import asynccontextmanager

import pytest

from vodloader.emotes.live import (
    Added, BTTVFeed, LiveEmoteUpdates, Removed, SevenTVFeed, bttv_changes, seventv_changes,
)
from vodloader.emotes.matching import EmoteRef
from vodloader.emotes.providers import EmoteRegistry

STV = lambda id: EmoteRef('7tv', id)
BTTV = lambda id: EmoteRef('bttv', id)


def dispatch(**body):
    return {'op': 0, 'd': {'type': 'emote_set.update', 'body': {'id': 'set-1', **body}}}


# --- reading 7TV events ---------------------------------------------------

def test_seventv_added_emote():
    message = dispatch(pushed=[{'key': 'emotes', 'value': {'id': 'e1', 'name': 'catJAM'}}])
    assert seventv_changes(message) == ('set-1', [Added('catJAM', STV('e1'))])


def test_seventv_removed_emote():
    message = dispatch(pulled=[{'key': 'emotes', 'old_value': {'id': 'e1', 'name': 'catJAM'}}])
    assert seventv_changes(message) == ('set-1', [Removed(STV('e1'))])


def test_seventv_renamed_emote_is_a_removal_then_an_addition():
    message = dispatch(updated=[{'key': 'emotes', 'old_value': {'id': 'e1', 'name': 'old'},
                                 'value': {'id': 'e1', 'name': 'new'}}])
    assert seventv_changes(message) == ('set-1', [Removed(STV('e1')), Added('new', STV('e1'))])


def test_seventv_messages_that_are_not_emote_changes_are_ignored():
    assert seventv_changes({'op': 2, 'd': {'count': 3}}) is None
    assert seventv_changes({'op': 0, 'd': {'type': 'user.update', 'body': {'id': 'u'}}}) is None
    assert seventv_changes(dispatch(pushed=[{'key': 'name', 'value': 'New set name'}])) == ('set-1', [])
    assert seventv_changes({'op': 0, 'd': 'garbage'}) is None


# --- reading BTTV events --------------------------------------------------

def test_bttv_added_emote():
    message = {'name': 'emote_create', 'data': {'channel': 'twitch:42', 'emote': {'id': 'b1', 'code': 'catJAM'}}}
    assert bttv_changes(message) == (42, [Added('catJAM', BTTV('b1'))])


def test_bttv_removed_emote():
    message = {'name': 'emote_delete', 'data': {'channel': 'twitch:42', 'emoteId': 'b1'}}
    assert bttv_changes(message) == (42, [Removed(BTTV('b1'))])


def test_bttv_renamed_emote():
    message = {'name': 'emote_update', 'data': {'channel': 'twitch:42', 'emote': {'id': 'b1', 'code': 'new'}}}
    assert bttv_changes(message) == (42, [Removed(BTTV('b1')), Added('new', BTTV('b1'))])


def test_bttv_other_messages_are_ignored():
    assert bttv_changes({'name': 'lookup_user', 'data': {'channel': 'twitch:42'}}) is None
    assert bttv_changes({'name': 'emote_create', 'data': {'channel': 'youtube:abc', 'emote': {'id': 'b', 'code': 'x'}}}) is None
    assert bttv_changes({'name': 'emote_create', 'data': 'garbage'}) is None


# --- applying changes to what the chat bot looks up -------------------------

class Clock:
    now = 0.0

    def __call__(self):
        return self.now


def registry_with(*fetches, clock=None):
    results = list(fetches)

    async def fetcher(channel_id):
        return dict(results.pop(0) if len(results) > 1 else results[0])

    return EmoteRegistry(fetcher, ttl=600, clock=clock or Clock())


def names(registry, channel_id=42):
    return asyncio.run(registry.names_for(channel_id))


def test_added_emote_is_usable_straight_away():
    registry = registry_with({'old': STV('e0')})
    names(registry)
    registry.apply_changes(42, [Added('catJAM', STV('e1'))])
    assert names(registry) == {'old': STV('e0'), 'catJAM': STV('e1')}


def test_removed_emote_stops_matching_straight_away():
    registry = registry_with({'old': STV('e0'), 'keep': BTTV('b0')})
    names(registry)
    registry.apply_changes(42, [Removed(STV('e0'))])
    assert names(registry) == {'keep': BTTV('b0')}


def test_changes_only_touch_their_own_channel():
    registry = registry_with({'old': STV('e0')})
    registry.apply_changes(42, [Added('catJAM', STV('e1'))])
    assert names(registry, 42) == {'old': STV('e0'), 'catJAM': STV('e1')}
    assert names(registry, 99) == {'old': STV('e0')}


def test_a_live_change_outlasts_a_refresh_that_has_not_caught_up_yet():
    # The providers' REST endpoints are cached, so a refresh soon after an
    # event can still return the old list.
    clock = Clock()
    registry = registry_with({'old': STV('e0')}, clock=clock)
    names(registry)
    registry.apply_changes(42, [Added('catJAM', STV('e1')), Removed(STV('e0'))])
    clock.now = 601                                   # refresh happens, still the old list
    assert names(registry) == {'catJAM': STV('e1')}


def test_refreshed_lists_are_trusted_again_once_the_change_is_old():
    clock = Clock()
    registry = registry_with({'old': STV('e0')}, clock=clock)
    names(registry)
    registry.apply_changes(42, [Added('catJAM', STV('e1'))])
    clock.now = 3600
    assert names(registry) == {'old': STV('e0')}


def test_added_emote_does_not_take_a_name_from_a_preferred_provider():
    registry = registry_with({'OMEGALUL': STV('e0')})
    names(registry)
    registry.apply_changes(42, [Added('OMEGALUL', BTTV('b1'))])
    assert names(registry) == {'OMEGALUL': STV('e0')}
    registry.apply_changes(42, [Added('OMEGALUL', STV('e9'))])
    assert names(registry) == {'OMEGALUL': STV('e9')}


# --- the connections --------------------------------------------------------

CLOSE = object()


class FakeSocket:
    def __init__(self):
        self.sent = []
        self.incoming = asyncio.Queue()

    async def send(self, message):
        self.sent.append(message)

    def __aiter__(self):
        return self

    async def __anext__(self):
        message = await self.incoming.get()
        if message is CLOSE:
            raise StopAsyncIteration
        return message


class FakeNetwork:
    """Hands out a new FakeSocket per connection, keyed by URL."""

    def __init__(self):
        self.sockets = {}
        self.opened = asyncio.Event()

    @asynccontextmanager
    async def connect(self, url):
        socket = FakeSocket()
        self.sockets.setdefault(url, []).append(socket)
        self.opened.set()
        yield socket

    def latest(self, url):
        return self.sockets[url][-1]


class RecordingRegistry:
    def __init__(self):
        self.changes, self.invalidated = [], []

    def apply_changes(self, channel_id, changes):
        self.changes.append((channel_id, changes))

    def invalidate(self, channel_id):
        self.invalidated.append(channel_id)


async def get_json(url):
    if url.endswith('/users/twitch/42'):
        return {'emote_set': {'id': 'set-42'}}
    if url.endswith('/users/twitch/43'):
        return {'emote_set': {'id': 'set-43'}}
    raise LookupError(url)


async def settle():
    for _ in range(20):
        await asyncio.sleep(0)


def run_live(scenario):
    async def run():
        network, registry = FakeNetwork(), RecordingRegistry()

        async def no_wait(seconds):
            await asyncio.sleep(0)

        live = LiveEmoteUpdates(registry, connect=network.connect, get_json=get_json, sleep=no_wait)
        try:
            return await scenario(live, network, registry)
        finally:
            await live.stop()
    return asyncio.run(run())


SUBSCRIBE_42 = {'op': 35, 'd': {'type': 'emote_set.update', 'condition': {'object_id': 'set-42'}}}


def test_watched_channels_are_subscribed_on_both_feeds_when_it_starts():
    async def scenario(live, network, registry):
        await live.watch(42)
        await live.start()
        await settle()
        return network.latest(SevenTVFeed.url).sent, network.latest(BTTVFeed.url).sent
    seventv_sent, bttv_sent = run_live(scenario)
    assert seventv_sent == [SUBSCRIBE_42]
    assert bttv_sent == [{'name': 'join_channel', 'data': {'name': 'twitch:42'}}]


def test_channel_watched_later_is_subscribed_on_the_open_connections():
    async def scenario(live, network, registry):
        await live.start()
        await settle()
        await live.watch(42)
        await settle()
        return network.latest(SevenTVFeed.url).sent, network.latest(BTTVFeed.url).sent
    seventv_sent, bttv_sent = run_live(scenario)
    assert seventv_sent == [SUBSCRIBE_42]
    assert bttv_sent == [{'name': 'join_channel', 'data': {'name': 'twitch:42'}}]


def test_unwatched_channel_is_unsubscribed():
    async def scenario(live, network, registry):
        await live.watch(42)
        await live.start()
        await settle()
        await live.unwatch(42)
        await settle()
        return network.latest(SevenTVFeed.url).sent[-1], network.latest(BTTVFeed.url).sent[-1]
    seventv_last, bttv_last = run_live(scenario)
    assert seventv_last == {'op': 36, 'd': {'type': 'emote_set.update', 'condition': {'object_id': 'set-42'}}}
    assert bttv_last == {'name': 'part_channel', 'data': {'name': 'twitch:42'}}


def test_events_reach_the_registry_for_the_right_channel():
    async def scenario(live, network, registry):
        await live.watch(42)
        await live.watch(43)
        await live.start()
        await settle()
        await network.latest(SevenTVFeed.url).incoming.put({'op': 0, 'd': {'type': 'emote_set.update', 'body': {
            'id': 'set-43', 'pushed': [{'key': 'emotes', 'value': {'id': 'e1', 'name': 'catJAM'}}]}}})
        await network.latest(BTTVFeed.url).incoming.put(
            {'name': 'emote_delete', 'data': {'channel': 'twitch:42', 'emoteId': 'b1'}})
        await settle()
        return registry.changes
    changes = run_live(scenario)
    assert (43, [Added('catJAM', STV('e1'))]) in changes
    assert (42, [Removed(BTTV('b1'))]) in changes
    assert len(changes) == 2


def test_channel_without_a_seventv_account_is_skipped_quietly():
    async def scenario(live, network, registry):
        await live.watch(7)                           # get_json raises LookupError for 7
        await live.watch(42)
        await live.start()
        await settle()
        return network.latest(SevenTVFeed.url).sent, network.latest(BTTVFeed.url).sent
    seventv_sent, bttv_sent = run_live(scenario)
    assert seventv_sent == [SUBSCRIBE_42]
    assert len(bttv_sent) == 2


def test_dropped_connection_reconnects_resubscribes_and_refreshes():
    async def scenario(live, network, registry):
        await live.watch(42)
        await live.start()
        await settle()
        await network.latest(SevenTVFeed.url).incoming.put(CLOSE)
        await settle()
        return len(network.sockets[SevenTVFeed.url]), network.latest(SevenTVFeed.url).sent, registry.invalidated
    connections, resent, invalidated = run_live(scenario)
    assert connections == 2
    assert resent == [SUBSCRIBE_42]
    # Anything that changed while disconnected was missed, so fetch the list again.
    assert invalidated == [42]


def test_a_malformed_event_does_not_end_the_connection():
    async def scenario(live, network, registry):
        await live.watch(42)
        await live.start()
        await settle()
        socket = network.latest(BTTVFeed.url)
        await socket.incoming.put({'name': 'emote_create', 'data': None})
        await socket.incoming.put('not even a dict')
        await socket.incoming.put({'name': 'emote_delete', 'data': {'channel': 'twitch:42', 'emoteId': 'b1'}})
        await settle()
        return len(network.sockets[BTTVFeed.url]), registry.changes
    connections, changes = run_live(scenario)
    assert connections == 1
    assert changes == [(42, [Removed(BTTV('b1'))])]
