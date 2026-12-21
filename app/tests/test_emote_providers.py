import asyncio

import pytest

from vodloader.emotes.matching import EmoteRef
from vodloader.emotes.providers import EmoteRegistry, fetch_channel_emotes

BTTV_GLOBAL = [{'id': 'b-global', 'code': ':tf:', 'imageType': 'png', 'animated': False}]
BTTV_CHANNEL = {
    'id': 'x',
    'channelEmotes': [{'id': 'b-chan', 'code': 'catJAM', 'imageType': 'gif', 'animated': True}],
    'sharedEmotes': [{'id': 'b-shared', 'code': 'OMEGALUL', 'imageType': 'png', 'animated': False}],
}
FFZ_GLOBAL = {
    'default_sets': [3],
    'sets': {
        '3': {'emoticons': [{'id': 9, 'name': 'ZrehplaR'}]},
        '99': {'emoticons': [{'id': 1, 'name': 'NotDefault'}]},
    },
}
FFZ_CHANNEL = {
    'room': {'set': 166907},
    'sets': {'166907': {'emoticons': [{'id': 720507, 'name': 'OMEGALUL'}]}},
}
STV_GLOBAL = {'emotes': [{'id': 's-global', 'name': 'SteerR', 'data': {'animated': True}}]}
STV_CHANNEL = {'emote_set': {'emotes': [
    {'id': 's-chan', 'name': 'OMEGALUL', 'data': {'animated': False}},
    {'id': 's-renamed', 'name': 'aliasName', 'data': {'name': 'originalName'}},
]}}

RESPONSES = {
    'https://api.betterttv.net/3/cached/emotes/global': BTTV_GLOBAL,
    'https://api.betterttv.net/3/cached/users/twitch/42': BTTV_CHANNEL,
    'https://api.frankerfacez.com/v1/set/global': FFZ_GLOBAL,
    'https://api.frankerfacez.com/v1/room/id/42': FFZ_CHANNEL,
    'https://7tv.io/v3/emote-sets/global': STV_GLOBAL,
    'https://7tv.io/v3/users/twitch/42': STV_CHANNEL,
}


def fake_get_json(responses=RESPONSES, missing=()):
    async def get_json(url):
        if url in missing:
            raise LookupError(f'404 for {url}')
        return responses[url]
    return get_json


def fetch(**kwargs):
    return asyncio.run(fetch_channel_emotes(42, fake_get_json(**kwargs)))


def test_collects_global_and_channel_emotes_from_every_provider():
    names = fetch()
    assert names[':tf:'] == EmoteRef('bttv', 'b-global')
    assert names['catJAM'] == EmoteRef('bttv', 'b-chan')
    assert names['ZrehplaR'] == EmoteRef('ffz', '9')
    assert names['SteerR'] == EmoteRef('7tv', 's-global')


def test_ffz_global_only_uses_default_sets():
    assert 'NotDefault' not in fetch()


def test_seventv_uses_the_channel_alias_not_the_original_name():
    names = fetch()
    assert names['aliasName'] == EmoteRef('7tv', 's-renamed')
    assert 'originalName' not in names


def test_same_name_prefers_seventv_then_bttv_then_ffz():
    assert fetch()['OMEGALUL'] == EmoteRef('7tv', 's-chan')
    without_7tv = fetch(missing=('https://7tv.io/v3/users/twitch/42',))
    assert without_7tv['OMEGALUL'] == EmoteRef('bttv', 'b-shared')


def test_channel_without_an_account_on_a_provider_still_gets_the_rest():
    names = fetch(missing=(
        'https://api.betterttv.net/3/cached/users/twitch/42',
        'https://api.frankerfacez.com/v1/room/id/42',
    ))
    assert names[':tf:'] == EmoteRef('bttv', 'b-global')
    assert names['OMEGALUL'] == EmoteRef('7tv', 's-chan')
    assert 'catJAM' not in names


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def make_registry(results, clock):
    calls = []

    async def fetcher(channel_id):
        calls.append(channel_id)
        result = results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    return EmoteRegistry(fetcher, ttl=600, clock=clock), calls


def test_registry_fetches_once_and_reuses_within_ttl():
    async def run():
        registry, calls = make_registry([{'a': EmoteRef('bttv', '1')}], Clock())
        first = await registry.names_for(42)
        second = await registry.names_for(42)
        return first, second, calls
    first, second, calls = asyncio.run(run())
    assert first == second == {'a': EmoteRef('bttv', '1')}
    assert calls == [42]


def test_registry_refreshes_after_ttl():
    async def run():
        clock = Clock()
        registry, calls = make_registry([{'a': EmoteRef('bttv', '1')}, {'b': EmoteRef('bttv', '2')}], clock)
        await registry.names_for(42)
        clock.now = 601
        return await registry.names_for(42), calls
    names, calls = asyncio.run(run())
    assert names == {'b': EmoteRef('bttv', '2')}
    assert calls == [42, 42]


def test_registry_keeps_old_emotes_when_a_refresh_fails():
    async def run():
        clock = Clock()
        registry, _ = make_registry([{'a': EmoteRef('bttv', '1')}, RuntimeError('down')], clock)
        await registry.names_for(42)
        clock.now = 601
        return await registry.names_for(42)
    assert asyncio.run(run()) == {'a': EmoteRef('bttv', '1')}


def test_registry_returns_no_emotes_when_the_first_fetch_fails():
    async def run():
        registry, _ = make_registry([RuntimeError('down')], Clock())
        return await registry.names_for(42)
    assert asyncio.run(run()) == {}


def test_registry_retries_soon_after_a_failed_fetch_instead_of_waiting_a_full_ttl():
    async def run():
        clock = Clock()
        registry, calls = make_registry([RuntimeError('down'), {'a': EmoteRef('bttv', '1')}], clock)
        await registry.names_for(42)
        clock.now = 61
        return await registry.names_for(42), calls
    names, calls = asyncio.run(run())
    assert names == {'a': EmoteRef('bttv', '1')}
    assert calls == [42, 42]


def test_a_provider_outage_fails_the_whole_fetch_so_stale_emotes_are_kept():
    async def get_json(url):
        if '7tv.io' in url:
            raise RuntimeError('503')
        return RESPONSES[url]
    with pytest.raises(RuntimeError):
        asyncio.run(fetch_channel_emotes(42, get_json))
