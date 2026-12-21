"""Lays messages out in a real headless Chromium; skipped where none is installed."""
import asyncio

import numpy as np
import pytest

from vodloader.emotes.images import EmoteImage
from vodloader.emotes.matching import EmoteRef
from vodloader.post.chat.layout import ChatStyle, layout_lines
from vodloader.post.chat.lines import ChatLine, EmoteUse

playwright_api = pytest.importorskip('playwright.async_api')

WIDTH = 300
STYLE = ChatStyle(width=WIDTH, font_family='monospace', font_size=14)
CATJAM = EmoteRef('bttv', 'b1')
MISSING = EmoteRef('7tv', 'gone')


def emote_image(width=56, height=56, frames=1):
    data = np.zeros((height, width, 4), dtype=np.uint8)
    data[:, :] = (0, 255, 0, 255)
    return EmoteImage([data.copy() for _ in range(frames)], [0.1] * frames)


def line(text='hello', start=0.0, color='#ff0000', parts=None):
    return ChatLine(start=start, username='someone', color=color, parts=parts if parts is not None else [text])


def layout(lines, emotes=None, **kwargs):
    async def run():
        async with playwright_api.async_playwright() as playwright:
            try:
                browser = await playwright.chromium.launch(args=['--no-sandbox'])
            except Exception as e:
                pytest.skip(f'Chromium is not available: {e}')
            try:
                page = await browser.new_page()
                return await layout_lines(page, lines, emotes or {}, STYLE, **kwargs)
            finally:
                await browser.close()
    return asyncio.run(run())


def test_each_line_becomes_a_strip_as_wide_as_the_overlay():
    strips = layout([line('one', start=1.5), line('two', start=2.5)])
    assert [s.start for s in strips] == [1.5, 2.5]
    assert all(s.image.shape[1] == WIDTH and s.image.shape[2] == 4 for s in strips)
    assert all(s.image.dtype == np.uint8 for s in strips)


def test_text_is_drawn_on_a_transparent_background():
    strip = layout([line('hello')])[0]
    alpha = strip.image[..., 3]
    assert alpha.max() == 255
    assert (alpha == 0).mean() > 0.5


def test_username_uses_its_twitch_colour():
    image = layout([line('x', color='#ff0000')])[0].image
    solid = image[image[..., 3] == 255]
    assert ((solid[:, 0] > 200) & (solid[:, 1] < 60) & (solid[:, 2] < 60)).any()


def test_long_message_wraps_into_a_taller_strip():
    short, long = layout([line('hi'), line('word ' * 40)])
    assert long.image.shape[0] > short.image.shape[0] * 3


def test_strips_do_not_bleed_into_each_other():
    alone = layout([line('first')])[0]
    first = layout([line('first'), line('second ' * 20)])[0]
    assert np.array_equal(alone.image, first.image)


def test_emote_leaves_an_empty_slot_of_its_scaled_size():
    parts = ['look ', EmoteUse(CATJAM, 'catJAM'), ' nice']
    strip = layout([line(parts=parts)], {CATJAM: emote_image(112, 56, frames=3)})[0]
    assert len(strip.slots) == 1
    slot = strip.slots[0]
    # 56px tall source scaled to the style's emote height, keeping its 2:1 shape.
    assert (slot.emote.height, slot.emote.width) == (STYLE.emote_height, STYLE.emote_height * 2)
    assert len(slot.emote.frames) == 3
    # An emote is taller than a line of text. It may poke above its message,
    # but only into the 4px gap below the previous one, and never below its
    # own strip, so emotes on neighbouring lines cannot overlap.
    assert -4 <= slot.y and slot.y + slot.emote.height <= strip.image.shape[0]
    assert 0 <= slot.x and slot.x + slot.emote.width <= WIDTH
    hole = strip.image[max(slot.y, 0):slot.y + slot.emote.height, slot.x:slot.x + slot.emote.width]
    assert hole.size and not hole[..., 3].any()


def test_emote_without_an_image_is_written_out_as_text():
    with_text = layout([line(parts=['look ', EmoteUse(MISSING, 'catJAM')])], {MISSING: None})[0]
    plain = layout([line('look catJAM')])[0]
    assert with_text.slots == []
    assert np.array_equal(with_text.image, plain.image)


def test_markup_in_a_message_is_shown_not_interpreted():
    sneaky = layout([line('<b>bold</b><img src=x>')])[0]
    assert sneaky.slots == []
    assert sneaky.image[..., 3].max() == 255
    assert sneaky.image.shape[0] < 80


def test_many_lines_are_laid_out_in_batches_and_stay_in_order():
    lines = [line('m' * (i + 1), start=float(i)) for i in range(7)]
    batched = layout(lines, batch_size=3)
    together = layout(lines, batch_size=100)
    assert [s.start for s in batched] == [float(i) for i in range(7)]
    assert all(np.array_equal(a.image, b.image) for a, b in zip(batched, together))


def test_no_lines_is_no_strips():
    assert layout([]) == []
