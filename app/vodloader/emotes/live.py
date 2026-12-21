"""
Live emote changes from 7TV and BetterTTV.

Both services push an event over a WebSocket when a channel adds, removes or
renames an emote. Applying those to the EmoteRegistry means a new emote is
recognised in chat within moments, instead of at the next periodic refresh.
FrankerFaceZ has no such feed and is only refreshed periodically, which also
covers anything missed here.
"""

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Optional, Set, Tuple, Union

from .matching import EmoteRef
from .providers import SEVENTV_CHANNEL, get_json as default_get_json

logger = logging.getLogger('vodloader.emotes.live')


@dataclass(frozen=True)
class Added:
    """An emote now usable under this name."""
    name: str
    ref: EmoteRef


@dataclass(frozen=True)
class Removed:
    """An emote no longer usable under whatever name it had."""
    ref: EmoteRef


Change = Union[Added, Removed]


def _emote(value: Any, name_key: str) -> Optional[Tuple[str, str]]:
    """(id, name) from an emote object, or None if it is not one."""
    if isinstance(value, dict) and value.get('id') and value.get(name_key):
        return str(value['id']), str(value[name_key])
    return None


def seventv_changes(message: Any) -> Optional[Tuple[str, List[Change]]]:
    """Read a 7TV event: (emote set ID, changes), or None if it is not an emote set update."""
    try:
        if message.get('op') != 0 or message['d'].get('type') != 'emote_set.update':
            return None
        body = message['d']['body']
        set_id = str(body['id'])
    except (AttributeError, KeyError, TypeError):
        return None

    changes: List[Change] = []
    for item in body.get('pulled') or []:
        old = _emote(item.get('old_value'), 'name')
        if old:
            changes.append(Removed(EmoteRef('7tv', old[0])))
    for item in body.get('updated') or []:
        old, new = _emote(item.get('old_value'), 'name'), _emote(item.get('value'), 'name')
        if old and new:
            changes.append(Removed(EmoteRef('7tv', old[0])))
            changes.append(Added(new[1], EmoteRef('7tv', new[0])))
    for item in body.get('pushed') or []:
        new = _emote(item.get('value'), 'name')
        if new:
            changes.append(Added(new[1], EmoteRef('7tv', new[0])))
    return set_id, changes


def bttv_changes(message: Any) -> Optional[Tuple[int, List[Change]]]:
    """Read a BetterTTV event: (Twitch channel ID, changes), or None if it is not an emote change."""
    try:
        event, data = message['name'], message['data']
        provider, _, channel = data['channel'].partition(':')
        if provider != 'twitch':
            return None
        channel_id = int(channel)
        if event == 'emote_delete':
            return channel_id, [Removed(EmoteRef('bttv', str(data['emoteId'])))]
        emote = _emote(data.get('emote'), 'code')
        if emote and event == 'emote_create':
            return channel_id, [Added(emote[1], EmoteRef('bttv', emote[0]))]
        if emote and event == 'emote_update':
            ref = EmoteRef('bttv', emote[0])
            return channel_id, [Removed(ref), Added(emote[1], ref)]
    except (AttributeError, KeyError, TypeError, ValueError):
        pass
    return None


class SevenTVFeed:
    """7TV's EventAPI: subscriptions are per emote set, so each channel's set is looked up."""
    url = 'wss://events.7tv.io/v3'

    def __init__(self, get_json: Callable[[str], Awaitable[Any]]) -> None:
        self._get_json = get_json
        self._sets: Dict[int, str] = {}

    def _command(self, op: int, set_id: str) -> dict:
        return {'op': op, 'd': {'type': 'emote_set.update', 'condition': {'object_id': set_id}}}

    async def subscribe(self, socket: Any, channel_id: int) -> None:
        try:
            user = await self._get_json(SEVENTV_CHANNEL.format(channel_id=channel_id))
        except LookupError:
            return                      # the channel does not use 7TV
        set_id = (user.get('emote_set') or {}).get('id')
        if set_id:
            self._sets[channel_id] = str(set_id)
            await socket.send(self._command(35, str(set_id)))

    async def unsubscribe(self, socket: Any, channel_id: int) -> None:
        set_id = self._sets.pop(channel_id, None)
        if set_id:
            await socket.send(self._command(36, set_id))

    def changes(self, message: Any) -> Optional[Tuple[int, List[Change]]]:
        parsed = seventv_changes(message)
        if parsed:
            for channel_id, set_id in self._sets.items():
                if set_id == parsed[0]:
                    return channel_id, parsed[1]
        return None


class BTTVFeed:
    """BetterTTV's socket: join a channel to hear about its emotes."""
    url = 'wss://sockets.betterttv.net/ws'

    async def subscribe(self, socket: Any, channel_id: int) -> None:
        await socket.send({'name': 'join_channel', 'data': {'name': f'twitch:{channel_id}'}})

    async def unsubscribe(self, socket: Any, channel_id: int) -> None:
        await socket.send({'name': 'part_channel', 'data': {'name': f'twitch:{channel_id}'}})

    def changes(self, message: Any) -> Optional[Tuple[int, List[Change]]]:
        return bttv_changes(message)


class _Socket:
    """A WebSocket that sends and yields JSON objects."""

    def __init__(self, ws: Any) -> None:
        self._ws = ws

    async def send(self, message: dict) -> None:
        await self._ws.send_json(message)

    async def __aiter__(self) -> AsyncIterator[Any]:
        import aiohttp

        async for frame in self._ws:
            if frame.type == aiohttp.WSMsgType.TEXT:
                try:
                    yield json.loads(frame.data)
                except ValueError:
                    continue


@asynccontextmanager
async def ws_connect(url: str):
    import aiohttp

    async with aiohttp.ClientSession() as session:
        # The ping notices a dead connection, so a silent drop becomes a reconnect.
        async with session.ws_connect(url, heartbeat=30) as ws:
            yield _Socket(ws)


class LiveEmoteUpdates:
    """Keeps the feeds connected and passes emote changes to the registry."""

    def __init__(
        self,
        registry: Any,
        connect: Callable[[str], Any] = ws_connect,
        get_json: Callable[[str], Awaitable[Any]] = default_get_json,
        retry_delay: float = 5,
        max_retry_delay: float = 300,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._registry = registry
        self._connect = connect
        self._retry_delay = retry_delay
        self._max_retry_delay = max_retry_delay
        self._sleep = sleep
        self._feeds = [SevenTVFeed(get_json), BTTVFeed()]
        self._sockets: Dict[int, Any] = {}       # feed index -> open socket
        self._channels: Set[int] = set()
        self._tasks: List[asyncio.Task] = []

    async def watch(self, channel_id: int) -> None:
        """Start following a channel's emote changes."""
        if channel_id in self._channels:
            return
        self._channels.add(channel_id)
        for index, socket in list(self._sockets.items()):
            await self._safely(self._feeds[index].subscribe(socket, channel_id), 'subscribe', channel_id)

    async def unwatch(self, channel_id: int) -> None:
        """Stop following a channel."""
        if channel_id not in self._channels:
            return
        self._channels.discard(channel_id)
        for index, socket in list(self._sockets.items()):
            await self._safely(self._feeds[index].unsubscribe(socket, channel_id), 'unsubscribe', channel_id)

    async def _safely(self, action: Awaitable[None], what: str, channel_id: int) -> None:
        try:
            await action
        except Exception as e:
            logger.warning(f'Could not {what} emote updates for channel {channel_id}: {e}')

    async def start(self) -> None:
        if not self._tasks:
            self._tasks = [asyncio.create_task(self._run(index)) for index in range(len(self._feeds))]

    async def stop(self) -> None:
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _run(self, index: int) -> None:
        """Stay connected to one feed, reconnecting with a growing delay."""
        feed = self._feeds[index]
        delay = self._retry_delay
        reconnecting = False
        while True:
            try:
                async with self._connect(feed.url) as socket:
                    self._sockets[index] = socket
                    for channel_id in list(self._channels):
                        await self._safely(feed.subscribe(socket, channel_id), 'subscribe', channel_id)
                        if reconnecting:
                            # Changes made while disconnected were missed.
                            self._registry.invalidate(channel_id)
                    logger.info(f'Listening for emote changes on {feed.url}')
                    delay = self._retry_delay
                    async for message in socket:
                        self._handle(feed, message)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning(f'Emote feed {feed.url} failed: {e}')
            finally:
                self._sockets.pop(index, None)
            reconnecting = True
            await self._sleep(delay)
            delay = min(delay * 2, self._max_retry_delay)

    def _handle(self, feed: Any, message: Any) -> None:
        try:
            parsed = feed.changes(message)
            if parsed and parsed[1]:
                logger.info(f'Emote change in channel {parsed[0]}: {parsed[1]}')
                self._registry.apply_changes(*parsed)
        except Exception as e:
            logger.warning(f'Ignoring emote event that could not be read: {e}')
