"""
Third-party emote lists (BetterTTV, FrankerFaceZ, 7TV) for a Twitch channel.
"""

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable, Dict, Iterable, Optional, Tuple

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


# When two providers have an emote with the same name, the higher one is used.
_PROVIDER_RANK = {'ffz': 1, 'bttv': 2, '7tv': 3}


class EmoteRegistry:
    """
    Caches each channel's emote names and refreshes them when they get old.

    Live changes (see emotes/live.py) are laid over the fetched list for a
    while, because the providers cache their REST responses and a refresh
    soon after a change can still return the old list.
    """

    RETRY_AFTER_FAILURE = 60

    def __init__(
        self,
        fetcher: Callable[[int], Awaitable[EmoteNames]] = fetch_channel_emotes,
        ttl: float = 600,
        clock: Callable[[], float] = time.monotonic,
        live_grace: float = 900,
    ) -> None:
        self._fetcher = fetcher
        self._ttl = ttl
        self._clock = clock
        self._names: Dict[int, EmoteNames] = {}
        self._refresh_at: Dict[int, float] = {}
        self._locks: Dict[int, asyncio.Lock] = {}
        self._live_grace = live_grace
        # channel -> emote -> (its name, or None if removed; when to forget this)
        self._live: Dict[int, Dict[EmoteRef, Tuple[Optional[str], float]]] = {}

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
            return self._with_live_changes(channel_id, self._names.get(channel_id, {}))

    def invalidate(self, channel_id: int) -> None:
        """Fetch this channel's emotes again the next time they are asked for."""
        self._refresh_at.pop(channel_id, None)

    def apply_changes(self, channel_id: int, changes: Iterable[Any]) -> None:
        """Record live additions and removals (Added / Removed from emotes/live.py)."""
        live = self._live.setdefault(channel_id, {})
        forget_at = self._clock() + self._live_grace
        for change in changes:
            live.pop(change.ref, None)      # re-insert so the latest change is applied last
            live[change.ref] = (getattr(change, 'name', None), forget_at)

    def _with_live_changes(self, channel_id: int, names: EmoteNames) -> EmoteNames:
        live = self._live.get(channel_id)
        if not live:
            return names
        now = self._clock()
        for ref in [ref for ref, (_, forget_at) in live.items() if now >= forget_at]:
            del live[ref]
        if not live:
            return names

        names = dict(names)
        for ref, (name, _) in live.items():
            for old_name in [n for n, existing in names.items() if existing == ref]:
                del names[old_name]
            if name is None:
                continue
            existing = names.get(name)
            if existing is None or _PROVIDER_RANK.get(ref.provider, 0) >= _PROVIDER_RANK.get(existing.provider, 0):
                names[name] = ref
        return names
