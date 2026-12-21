"""
Emote images: where to download them, an on-disk cache, and decoding into
frames that can be pasted onto chat overlay frames.
"""

import bisect
import io
import logging
import re
from dataclasses import dataclass, field
from itertools import accumulate
from pathlib import Path
from typing import Awaitable, Callable, Dict, List, Optional

import numpy as np
from PIL import Image, ImageSequence

from .matching import EmoteRef

logger = logging.getLogger('vodloader.emotes')

# Browsers play frames with a delay of 10ms or less at 100ms.
MIN_FRAME_DURATION = 0.011
DEFAULT_FRAME_DURATION = 0.1

_URLS = {
    'twitch': ['https://static-cdn.jtvnw.net/emoticons/v2/{id}/default/dark/2.0'],
    'bttv': ['https://cdn.betterttv.net/emote/{id}/2x'],
    '7tv': ['https://cdn.7tv.app/emote/{id}/2x.webp'],
    'ffz': [
        'https://cdn.frankerfacez.com/emote/{id}/animated/2',
        'https://cdn.frankerfacez.com/emote/{id}/2',
    ],
}


def emote_urls(ref: EmoteRef) -> List[str]:
    """Image URLs for an emote, in the order they should be tried."""
    return [url.format(id=ref.id) for url in _URLS.get(ref.provider, [])]


@dataclass
class EmoteImage:
    """An emote as RGBA frames (height x width x 4, uint8) with a duration each."""
    frames: List[np.ndarray]
    durations: List[float]
    # Cumulative frame end times in whole milliseconds, so that looping does
    # not drift or misplace a frame boundary through float rounding.
    _ends_ms: List[int] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._ends_ms = list(accumulate(round(d * 1000) for d in self.durations))

    @property
    def animated(self) -> bool:
        return len(self.frames) > 1

    @property
    def width(self) -> int:
        return self.frames[0].shape[1]

    @property
    def height(self) -> int:
        return self.frames[0].shape[0]

    def frame_index_at(self, seconds: float) -> int:
        """Which frame is showing at a point in time, looping forever."""
        if not self.animated:
            return 0
        position = round(seconds * 1000) % self._ends_ms[-1]
        return bisect.bisect_right(self._ends_ms, position)

    def resized(self, width: int, height: int) -> 'EmoteImage':
        if (width, height) == (self.width, self.height):
            return self
        frames = [
            np.asarray(Image.fromarray(frame, 'RGBA').resize((width, height), Image.LANCZOS))
            for frame in self.frames
        ]
        return EmoteImage(frames, list(self.durations))


def decode_emote(data: bytes) -> EmoteImage:
    """Decode a PNG, GIF or WebP, static or animated, into an EmoteImage."""
    image = Image.open(io.BytesIO(data))
    frames, durations = [], []
    for frame in ImageSequence.Iterator(image):
        # Convert first: WebP only reports a frame's duration once it is loaded.
        frames.append(np.array(frame.convert('RGBA')))
        duration = (frame.info.get('duration') or 0) / 1000
        durations.append(duration if duration >= MIN_FRAME_DURATION else DEFAULT_FRAME_DURATION)
    if not frames:
        raise ValueError('image has no frames')
    return EmoteImage(frames, durations)


async def get_bytes(url: str) -> bytes:
    """Download a URL. Raises LookupError on 404."""
    import aiohttp

    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(url) as response:
            if response.status == 404:
                raise LookupError(f'{url} returned 404')
            response.raise_for_status()
            return await response.read()


class EmoteStore:
    """Loads emote images, downloading each one once and keeping it on disk."""

    def __init__(
        self,
        cache_dir: Path,
        get_bytes: Callable[[str], Awaitable[bytes]] = get_bytes,
    ) -> None:
        self._cache_dir = Path(cache_dir)
        self._get_bytes = get_bytes
        self._loaded: Dict[EmoteRef, Optional[EmoteImage]] = {}

    def _path(self, ref: EmoteRef) -> Path:
        safe_id = re.sub(r'[^A-Za-z0-9_.-]', '_', ref.id)
        return self._cache_dir / ref.provider / safe_id

    async def get(self, ref: EmoteRef) -> Optional[EmoteImage]:
        """The emote's image, or None if it cannot be downloaded or decoded."""
        if ref not in self._loaded:
            self._loaded[ref] = await self._load(ref)
        return self._loaded[ref]

    async def _load(self, ref: EmoteRef) -> Optional[EmoteImage]:
        path = self._path(ref)
        if path.exists():
            try:
                return decode_emote(path.read_bytes())
            except Exception as e:
                logger.warning(f'Cached emote {ref} is unreadable, downloading again: {e}')

        for url in emote_urls(ref):
            try:
                data = await self._get_bytes(url)
                emote = decode_emote(data)
            except Exception as e:
                logger.debug(f'Could not load emote {ref} from {url}: {e}')
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            return emote

        logger.warning(f'Emote {ref} could not be loaded; it will be shown as text')
        return None
