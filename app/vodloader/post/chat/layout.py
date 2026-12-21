"""
Lays chat messages out once each, in a headless browser.

The browser does what it is good at: fonts, wrapping, Unicode and the
channel's CSS. Each message comes back as an image strip the width of the
overlay, with an empty hole where each emote goes. Emotes are pasted in per
video frame by ChatFrames, which is how animated ones stay in step with the
video instead of with the browser's clock.
"""

import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import List, Mapping, Optional, Sequence

import numpy as np
from PIL import Image
from playwright.async_api import Page

from vodloader.emotes.images import EmoteImage
from vodloader.emotes.matching import EmoteRef

from .frames import Slot, Strip
from .lines import ChatLine, EmoteUse

CSS_PATH = Path(__file__).parent.parent / 'chat_templates' / 'chat.css'

# Space the stylesheet leaves under the newest message.
BOTTOM_PADDING = 8


@dataclass
class ChatStyle:
    """How chat text looks. Defaults match ChannelConfig's."""
    width: int
    font_family: str = 'Roboto Mono'
    font_size: int = 14
    font_style: str = 'normal'
    font_weight: str = 'normal'
    text_color: str = '#ffffff'
    shadow_color: str = '#000000'
    shadow_size: int = 1

    @property
    def emote_height(self) -> int:
        """Emotes are drawn two text sizes tall, as Twitch does (28px at 14px text)."""
        return self.font_size * 2


def _page_html(style: ChatStyle) -> str:
    variables = {
        '--chat-font-family': f'{json.dumps(style.font_family)}, monospace',
        '--chat-font-size': f'{int(style.font_size)}px',
        '--chat-font-style': style.font_style,
        '--chat-font-weight': style.font_weight,
        '--chat-text-color': style.text_color,
        '--chat-text-shadow-color': style.shadow_color,
        '--chat-text-shadow-size': f'{int(style.shadow_size)}px',
        '--chat-overlay-width': f'{int(style.width)}px',
    }
    # Values come from channel settings; keep them from closing the rule or tag.
    declarations = '\n'.join(
        f'  {name}: {str(value).translate(str.maketrans("", "", ";{}<>"))};'
        for name, value in variables.items()
    )
    return f"""<!DOCTYPE html>
<html><head><meta charset="UTF-8">
<style>{CSS_PATH.read_text()}</style>
<style>
:root {{
{declarations}
}}
/* Messages are laid out in a plain top-to-bottom column here; stacking them
   from the bottom of the overlay happens when frames are built. */
html, body {{ background: transparent; height: auto; overflow: visible; }}
#chat-messages {{ position: static; display: block; padding: 0 12px; overflow: visible; }}
</style></head>
<body><div id="chat-messages"></div></body></html>"""


# Builds the messages with DOM calls and textContent, never innerHTML, so chat
# text cannot inject markup. Heights are rounded up to whole pixels so every
# message starts on a pixel row and strips can be cut apart cleanly.
_BUILD_JS = """
(lines) => {
    const box = document.getElementById('chat-messages');
    box.replaceChildren();
    const fallback = ['color-red', 'color-blue', 'color-green', 'color-purple',
                      'color-orange', 'color-pink', 'color-yellow', 'color-cyan'];
    for (const line of lines) {
        const message = document.createElement('div');
        message.className = 'chat-message';
        const name = document.createElement('span');
        name.className = 'chat-username';
        name.textContent = line.username + ':';
        if (/^#[0-9a-fA-F]{6}$/.test(line.color || '')) {
            name.style.color = line.color;
        } else {
            let hash = 0;
            for (let i = 0; i < line.username.length; i++) {
                hash = ((hash << 5) - hash + line.username.charCodeAt(i)) & 0xffffffff;
            }
            name.classList.add(fallback[Math.abs(hash) % fallback.length]);
        }
        const text = document.createElement('span');
        text.className = 'chat-text';
        text.append(' ');
        for (const part of line.parts) {
            if (part.text !== undefined) {
                text.append(part.text);
            } else {
                const emote = document.createElement('span');
                emote.className = 'chat-emote';
                emote.style.width = part.width + 'px';
                emote.style.height = part.height + 'px';
                text.append(emote);
            }
        }
        message.append(name, text);
        box.append(message);
    }
    for (const message of box.children) {
        message.style.height = Math.ceil(message.getBoundingClientRect().height) + 'px';
    }
    return Array.from(box.children, (message) => {
        const rect = message.getBoundingClientRect();
        const margin = parseFloat(getComputedStyle(message).marginBottom) || 0;
        return {
            top: Math.round(rect.top + window.scrollY),
            height: Math.round(rect.height + margin),
            slots: Array.from(message.querySelectorAll('.chat-emote'), (emote) => {
                const hole = emote.getBoundingClientRect();
                return {x: Math.round(hole.left), y: Math.round(hole.top - rect.top)};
            }),
        };
    });
}
"""


async def layout_lines(
    page: Page,
    lines: Sequence[ChatLine],
    emotes: Mapping[EmoteRef, Optional[EmoteImage]],
    style: ChatStyle,
    batch_size: int = 100,
) -> List[Strip]:
    """
    Render each line to a Strip.

    An emote whose image is missing from ``emotes`` (or is None) is written
    out as the word it replaced.
    """
    if not lines:
        return []

    await page.set_viewport_size({'width': style.width, 'height': 600})
    await page.set_content(_page_html(style))
    await page.evaluate('document.fonts.ready.then(() => true)')

    sized: dict = {}

    def slot_emote(ref: EmoteRef) -> Optional[EmoteImage]:
        if ref not in sized:
            emote = emotes.get(ref)
            if emote is not None:
                height = style.emote_height
                width = max(1, round(emote.width * height / emote.height))
                emote = emote.resized(width, height)
            sized[ref] = emote
        return sized[ref]

    strips: List[Strip] = []
    for offset in range(0, len(lines), batch_size):
        batch = lines[offset:offset + batch_size]
        payload, batch_emotes = [], []
        for line in batch:
            parts, line_emotes = [], []
            for part in line.parts:
                emote = slot_emote(part.ref) if isinstance(part, EmoteUse) else None
                if emote is not None:
                    parts.append({'width': emote.width, 'height': emote.height})
                    line_emotes.append(emote)
                else:
                    parts.append({'text': part.text if isinstance(part, EmoteUse) else part})
            payload.append({'username': line.username, 'color': line.color, 'parts': parts})
            batch_emotes.append(line_emotes)

        boxes = await page.evaluate(_BUILD_JS, payload)
        png = await page.screenshot(full_page=True, omit_background=True, type='png')
        sheet = np.array(Image.open(io.BytesIO(png)).convert('RGBA'))

        for line, box, line_emotes in zip(batch, boxes, batch_emotes):
            image = sheet[box['top']:box['top'] + box['height'], :style.width].copy()
            slots = [Slot(hole['x'], hole['y'], emote) for hole, emote in zip(box['slots'], line_emotes)]
            strip = Strip(line.start, image, slots)
            strip.compress()
            strips.append(strip)
    return strips
