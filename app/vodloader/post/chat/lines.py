"""
Turns stored chat messages into what the overlay shows: who said it, when in
the video, and the message split into text and emotes.
"""

from dataclasses import dataclass
from typing import Dict, List, Mapping, Optional, Union

from vodloader.emotes.matching import EmoteRef, Positions



@dataclass(frozen=True)
class EmoteUse:
    """An emote in a message, with the word it stands for."""
    ref: EmoteRef
    text: str


Part = Union[str, EmoteUse]


@dataclass
class ChatLine:
    """One chat message as it will be drawn."""
    start: float                  # seconds into the video
    username: str
    color: Optional[str]
    parts: List[Part]


def message_parts(
    content: Optional[str],
    twitch: Mapping[str, Positions],
    third_party: Mapping[EmoteRef, Positions],
) -> List[Part]:
    """
    Split a message into text and emotes using stored emote positions.

    Positions are inclusive and count code points. One that does not fit the
    message, or overlaps an earlier emote, is ignored and stays as text.
    """
    content = content or ''
    placed = [(start, end, EmoteRef('twitch', emote_id))
              for emote_id, places in twitch.items() for start, end in places]
    placed += [(start, end, ref) for ref, places in third_party.items() for start, end in places]

    parts: List[Part] = []
    cursor = 0
    for start, end, ref in sorted(placed, key=lambda item: item[:2]):
        if start < cursor or end < start or end >= len(content):
            continue
        if start > cursor:
            parts.append(content[cursor:start])
        parts.append(EmoteUse(ref, content[start:end + 1]))
        cursor = end + 1
    if cursor < len(content):
        parts.append(content[cursor:])
    return parts
