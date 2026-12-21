"""
Prepares a video's chat overlay: stored messages in, a ChatFrames out.

The slow, browser-based work (laying out each message once) all happens here,
up front. What is returned needs no browser and can produce any frame of the
overlay on demand.
"""

import asyncio
import logging
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Optional, Sequence, Set

from vodloader.emotes.images import EmoteImage, EmoteStore
from vodloader.emotes.matching import EmoteRef
from vodloader.models import Message
from vodloader.models.ChannelConfig import ChannelConfig

from .frames import ChatFrames
from .lines import ChatLine, EmoteUse, message_parts

logger = logging.getLogger('vodloader.chat_video.overlay')

# Emote images fetched at the same time.
MAX_EMOTE_DOWNLOADS = 8


def chat_lines(messages: Iterable[Message], video_start: datetime, duration: float) -> List[ChatLine]:
    """
    Chat lines for the messages sent while the video was recording, timed in
    seconds from the start of the video.
    """
    if video_start.tzinfo is None:
        video_start = video_start.replace(tzinfo=timezone.utc)

    lines = []
    for message in messages:
        start = (message.timestamp - video_start).total_seconds()
        if start < 0 or start > duration:
            continue
        lines.append(ChatLine(
            start=start,
            username=message.display_name,
            color=message.color,
            parts=message_parts(
                message.content, message.parse_emotes(), message.parse_third_party_emotes()),
        ))
    lines.sort(key=lambda line: line.start)
    return lines


def emotes_used(lines: Iterable[ChatLine]) -> Set[EmoteRef]:
    """Every distinct emote appearing in the lines."""
    return {part.ref for line in lines for part in line.parts if isinstance(part, EmoteUse)}


async def load_emotes(store: EmoteStore, refs: Iterable[EmoteRef]) -> Dict[EmoteRef, Optional[EmoteImage]]:
    """Load each emote's image; one that cannot be loaded maps to None."""
    refs = list(refs)
    limit = asyncio.Semaphore(MAX_EMOTE_DOWNLOADS)

    async def load(ref: EmoteRef) -> Optional[EmoteImage]:
        async with limit:
            return await store.get(ref)

    emotes = dict(zip(refs, await asyncio.gather(*(load(ref) for ref in refs))))
    missing = sum(1 for emote in emotes.values() if emote is None)
    if emotes:
        logger.info(f'Loaded {len(emotes) - missing} of {len(emotes)} emotes')
    return emotes


async def build_chat_frames(
    lines: Sequence[ChatLine],
    config: ChannelConfig,
    overlay_width: int,
    overlay_height: int,
    store: EmoteStore,
) -> ChatFrames:
    """Lay every line out once in a browser and return the frame builder."""
    # Imported here so the rest of this module works without a browser installed.
    from .browser_manager import browser_context
    from .layout import BOTTOM_PADDING, ChatStyle, layout_lines

    style = ChatStyle(
        width=overlay_width,
        font_family=config.get_chat_font_family(),
        font_size=config.get_chat_font_size(),
        font_style=config.get_chat_font_style(),
        font_weight=config.get_chat_font_weight(),
        text_color=config.get_chat_text_color(),
        shadow_color=config.get_chat_text_shadow_color(),
        shadow_size=config.get_chat_text_shadow_size(),
    )
    emotes = await load_emotes(store, emotes_used(lines))

    async with browser_context({'overlay_width': overlay_width, 'overlay_height': overlay_height}) as (_, page):
        strips = await layout_lines(page, lines, emotes, style)
    logger.info(f'Laid out {len(strips)} chat messages')

    return ChatFrames(
        strips,
        width=overlay_width,
        height=overlay_height,
        message_duration=config.get_chat_message_duration(),
        bottom_padding=BOTTOM_PADDING,
    )
