"""
Emote position tags.

Twitch sends native emotes in an IRC tag: ``id:start-end,start-end/id:...``,
with inclusive positions counted in code points. Third-party emotes (BTTV, FFZ,
7TV) are plain words in the message, so they are found here by matching words
against a channel's emote names and stored in the same style, with the provider
in front: ``provider:id:start-end,start-end/provider:id:...``.
"""

import re
from dataclasses import dataclass
from typing import Dict, List, Mapping, Optional, Tuple

Positions = List[Tuple[int, int]]

_WORD = re.compile(r'\S+')


@dataclass(frozen=True)
class EmoteRef:
    """An emote identified by the service that hosts it."""
    provider: str
    id: str


def _parse_positions(text: str) -> Positions:
    positions = []
    for place in text.split(','):
        start, end = place.split('-', 1)
        positions.append((int(start), int(end)))
    return positions


def parse_twitch_tag(tag: Optional[str]) -> Dict[str, Positions]:
    """Parse Twitch's emotes tag into emote ID -> positions."""
    emotes: Dict[str, Positions] = {}
    for section in (tag or '').split('/'):
        try:
            emote_id, places = section.split(':', 1)
            emotes[emote_id] = _parse_positions(places)
        except ValueError:
            continue
    return emotes


def parse_third_party_tag(tag: Optional[str]) -> Dict[EmoteRef, Positions]:
    """Parse a stored third-party tag into emote -> positions."""
    emotes: Dict[EmoteRef, Positions] = {}
    for section in (tag or '').split('/'):
        try:
            provider, emote_id, places = section.split(':', 2)
            emotes[EmoteRef(provider, emote_id)] = _parse_positions(places)
        except ValueError:
            continue
    return emotes


def format_third_party_tag(emotes: Mapping[EmoteRef, Positions]) -> Optional[str]:
    """Format emote -> positions for storage; None when there are none."""
    if not emotes:
        return None
    return '/'.join(
        f"{ref.provider}:{ref.id}:" + ','.join(f'{start}-{end}' for start, end in places)
        for ref, places in emotes.items()
    )


def find_third_party_emotes(
    content: str,
    names: Mapping[str, EmoteRef],
    twitch_tag: Optional[str] = None,
) -> Dict[EmoteRef, Positions]:
    """
    Find whole words in a message that are third-party emote names.

    Words Twitch already marked as native emotes are left alone.
    """
    taken = {start for places in parse_twitch_tag(twitch_tag).values() for start, _ in places}
    found: Dict[EmoteRef, Positions] = {}
    for word in _WORD.finditer(content or ''):
        ref = names.get(word.group())
        if ref is None or word.start() in taken:
            continue
        found.setdefault(ref, []).append((word.start(), word.end() - 1))
    return found
