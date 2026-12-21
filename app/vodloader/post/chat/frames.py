"""
Builds chat overlay frames from messages that were laid out once.

Each message is an image strip the width of the overlay. A frame is the strips
of the messages showing at that moment, stacked from the bottom with the
newest lowest, plus whichever frame of each animated emote belongs to that
moment of the video. Nothing here touches a browser, so a frame costs a few
array copies, and consecutive frames with nothing moving are the same buffer.
"""

import asyncio
import bisect
import zlib
from dataclasses import dataclass, field
from itertools import islice
from typing import AsyncIterator, Iterator, List, Optional, Sequence, Tuple

import numpy as np

from vodloader.emotes.images import EmoteImage


@dataclass
class Slot:
    """Where an emote goes inside a message strip. The emote is already slot-sized."""
    x: int
    y: int
    emote: EmoteImage


class Strip:
    """One laid-out message: when it appears (seconds into the video) and its image."""

    def __init__(self, start: float, image: np.ndarray, slots: Optional[List[Slot]] = None) -> None:
        self.start = start
        self.slots = slots if slots is not None else []
        self._image: Optional[np.ndarray] = image
        self._packed: Optional[bytes] = None
        self._shape = image.shape

    @property
    def image(self) -> np.ndarray:
        if self._image is not None:
            return self._image
        return np.frombuffer(zlib.decompress(self._packed), dtype=np.uint8).reshape(self._shape)

    @property
    def stored_bytes(self) -> int:
        """Memory held for the image."""
        return len(self._packed) if self._packed is not None else self._image.nbytes

    def compress(self) -> None:
        """
        Keep the image compressed and unpack it only when it is drawn.

        A strip is mostly transparent, so this shrinks it many times over. A
        long, busy stream has tens of thousands of strips and only a handful
        are on screen at once.
        """
        if self._image is not None:
            self._packed = zlib.compress(np.ascontiguousarray(self._image).tobytes(), 1)
            self._image = None


@dataclass
class _Placed:
    """An animated emote's visible rectangle on the frame and in the emote image."""
    emote: EmoteImage
    frame_y: int
    frame_x: int
    emote_y: int
    emote_x: int
    height: int
    width: int


def _blend(frame: np.ndarray, emote_frame: np.ndarray, placed: _Placed) -> None:
    """Draw part of an emote frame over the frame ("over" compositing, straight alpha)."""
    source = emote_frame[placed.emote_y:placed.emote_y + placed.height,
                         placed.emote_x:placed.emote_x + placed.width]
    target = frame[placed.frame_y:placed.frame_y + placed.height,
                   placed.frame_x:placed.frame_x + placed.width]
    if not target[..., 3].any():
        target[...] = source
        return
    source_alpha = source[..., 3:4].astype(np.float32) / 255
    target_alpha = target[..., 3:4].astype(np.float32) / 255 * (1 - source_alpha)
    alpha = source_alpha + target_alpha
    colour = source[..., :3] * source_alpha + target[..., :3] * target_alpha
    np.divide(colour, alpha, out=colour, where=alpha > 0)
    target[..., :3] = np.rint(colour)
    target[..., 3:4] = np.rint(alpha * 255)


class ChatFrames:
    """Produces the overlay frame for any moment of the video."""

    def __init__(
        self,
        strips: Sequence[Strip],
        width: int,
        height: int,
        message_duration: float,
        bottom_padding: int = 0,
    ) -> None:
        self.width = width
        self.height = height
        self._duration = message_duration
        self._bottom_padding = bottom_padding
        self._strips = sorted(strips, key=lambda strip: strip.start)
        self._starts = [strip.start for strip in self._strips]
        self._window: Optional[Tuple[int, int]] = None
        self._base = np.zeros((height, width, 4), dtype=np.uint8)
        self._animated: List[_Placed] = []
        self._last_key: Optional[tuple] = None
        self._last_frame = self._base

    def _build(self, first: int, end: int) -> None:
        """Draw everything that does not move for the messages [first, end)."""
        base = np.zeros((self.height, self.width, 4), dtype=np.uint8)
        animated: List[_Placed] = []
        bottom = self.height - self._bottom_padding
        for strip in reversed(self._strips[first:end]):
            if bottom <= 0:
                break
            image = strip.image[:, :self.width]
            top = bottom - image.shape[0]
            cut = max(0, -top)            # rows of the strip lost above the frame
            base[top + cut:bottom, :image.shape[1]] = image[cut:]
            for slot in strip.slots:
                placed = self._place(slot, top)
                if placed is None:
                    continue
                if slot.emote.animated:
                    animated.append(placed)
                else:
                    _blend(base, slot.emote.frames[0], placed)
            bottom = top
        self._base, self._animated = base, animated

    def _place(self, slot: Slot, strip_top: int) -> Optional[_Placed]:
        """Clip a slot to the frame; None if none of it is visible."""
        y, x = strip_top + slot.y, slot.x
        y0, x0 = max(y, 0), max(x, 0)
        y1 = min(y + slot.emote.height, self.height)
        x1 = min(x + slot.emote.width, self.width)
        if y1 <= y0 or x1 <= x0:
            return None
        return _Placed(slot.emote, y0, x0, y0 - y, x0 - x, y1 - y0, x1 - x0)

    def frame_at(self, seconds: float) -> np.ndarray:
        """The RGBA overlay frame (height x width x 4) at a moment. Do not modify it."""
        end = bisect.bisect_right(self._starts, seconds)
        first = bisect.bisect_right(self._starts, seconds - self._duration)
        if (first, end) != self._window:
            self._build(first, end)
            self._window = (first, end)
            self._last_key = None
        if not self._animated:
            return self._base

        indices = tuple(placed.emote.frame_index_at(seconds) for placed in self._animated)
        if indices != self._last_key:
            frame = self._base.copy()
            for placed, index in zip(self._animated, indices):
                _blend(frame, placed.emote.frames[index], placed)
            self._last_key, self._last_frame = indices, frame
        return self._last_frame

    def stream(self, fps: float, total_frames: int) -> Iterator[memoryview]:
        """Raw RGBA bytes for each video frame in turn."""
        for number in range(total_frames):
            yield memoryview(self.frame_at(number / fps)).cast('B')


async def batched_stream(
    chat: ChatFrames,
    fps: float,
    total_frames: int,
    batch_frames: int = 30,
) -> AsyncIterator[bytes]:
    """
    Raw RGBA frames for the whole video, a batch of frames per chunk.

    Frames are built on a worker thread so that composing a long video does
    not stall the event loop that is also recording streams and reading chat.
    """
    loop = asyncio.get_running_loop()
    frames = chat.stream(fps, total_frames)

    def next_batch() -> bytes:
        return b''.join(islice(frames, batch_frames))

    while True:
        chunk = await loop.run_in_executor(None, next_batch)
        if not chunk:
            return
        yield chunk
