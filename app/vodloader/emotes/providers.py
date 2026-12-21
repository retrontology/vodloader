"""
Third-party emote lists (BetterTTV, FrankerFaceZ, 7TV) for a Twitch channel.
"""

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable, Dict, Iterable, Optional

from .matching import EmoteRef

logger = logging.getLogger('vodloader.emotes')

EmoteNames = Dict[str, EmoteRef]
GetJson = Callable[[str], Awaitable[Any]]

BTTV_GLOBAL = 'https://api.betterttv.net/3/cached/emotes/global'
BTTV_CHANNEL = 'https://api.betterttv.net/3/cached/users/twitch/{channel_id}'
FFZ_GLOBAL = 'https://api.frankerfacez.com/v1/set/global'
FFZ_CHANNEL = 'https://api.frankerfacez.com/v1/room/id/{channel_id}'
SEVENTV_GLOBAL = 'https://7tv.io/v3/emote-sets/global'
SEVENTV_CHANNEL = 'https://7tv.io/v3/users/twitch/{channel_id}'


async def get_json(url: str) -> Any:
    """Fetch JSON. Raises LookupError on 404, which means 'no such channel here'."""
    import aiohttp

    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(url) as response:
            if response.status == 404:
                raise LookupError(f'{url} returned 404')
            response.raise_for_status()
            return await response.json(content_type=None)


def _bttv(emotes: Iterable[dict]) -> EmoteNames:
    return {e['code']: EmoteRef('bttv', str(e['id'])) for e in emotes}


def _ffz(data: dict, set_ids: Iterable[Any]) -> EmoteNames:
    names: EmoteNames = {}
    for set_id in set_ids:
        for e in data.get('sets', {}).get(str(set_id), {}).get('emoticons', []):
            names[e['name']] = EmoteRef('ffz', str(e['id']))
    return names


def _seventv(emote_set: Optional[dict]) -> EmoteNames:
    # 'name' is what the channel calls the emote, which is what people type.
    return {e['name']: EmoteRef('7tv', str(e['id'])) for e in (emote_set or {}).get('emotes', [])}


async def fetch_channel_emotes(channel_id: int, get_json: GetJson = get_json) -> EmoteNames:
    """
    Fetch every third-party emote usable in a channel, as name -> emote.

    A provider answering 404 for the channel just has no emotes for it. Any
    other failure raises, so a caller holding an older list can keep it.
    When a name exists on several providers, 7TV wins, then BTTV, then FFZ,
    and a channel emote wins over a global one.
    """
    async def optional(url: str) -> Any:
        try:
            return await get_json(url)
        except LookupError:
            return None

    bttv_global, bttv_channel, ffz_global, ffz_channel, stv_global, stv_channel = await asyncio.gather(
        get_json(BTTV_GLOBAL),
        optional(BTTV_CHANNEL.format(channel_id=channel_id)),
        get_json(FFZ_GLOBAL),
        optional(FFZ_CHANNEL.format(channel_id=channel_id)),
        get_json(SEVENTV_GLOBAL),
        optional(SEVENTV_CHANNEL.format(channel_id=channel_id)),
    )

    names: EmoteNames = {}
    names.update(_ffz(ffz_global, ffz_global.get('default_sets', [])))
    if ffz_channel:
        names.update(_ffz(ffz_channel, ffz_channel.get('sets', {}).keys()))
    names.update(_bttv(bttv_global))
    if bttv_channel:
        names.update(_bttv(bttv_channel.get('sharedEmotes', [])))
        names.update(_bttv(bttv_channel.get('channelEmotes', [])))
    names.update(_seventv(stv_global))
    if stv_channel:
        names.update(_seventv(stv_channel.get('emote_set')))
    return names


class EmoteRegistry:
    """Caches each channel's emote names and refreshes them when they get old."""

    RETRY_AFTER_FAILURE = 60

    def __init__(
        self,
        fetcher: Callable[[int], Awaitable[EmoteNames]] = fetch_channel_emotes,
        ttl: float = 600,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetcher = fetcher
        self._ttl = ttl
        self._clock = clock
        self._names: Dict[int, EmoteNames] = {}
        self._refresh_at: Dict[int, float] = {}
        self._locks: Dict[int, asyncio.Lock] = {}

    async def names_for(self, channel_id: int) -> EmoteNames:
        """Emote names for a channel; an older list (or none) if a refresh fails."""
        lock = self._locks.setdefault(channel_id, asyncio.Lock())
        async with lock:
            if self._clock() >= self._refresh_at.get(channel_id, 0):
                try:
                    self._names[channel_id] = await self._fetcher(channel_id)
                    self._refresh_at[channel_id] = self._clock() + self._ttl
                except Exception as e:
                    logger.warning(f'Could not refresh emotes for channel {channel_id}: {e}')
                    self._refresh_at[channel_id] = self._clock() + self.RETRY_AFTER_FAILURE
            return self._names.get(channel_id, {})
