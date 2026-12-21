import asyncio
import io

import numpy as np
import pytest
from PIL import Image

from vodloader.emotes.images import EmoteStore, decode_emote, emote_urls
from vodloader.emotes.matching import EmoteRef

RED = (255, 0, 0, 255)
BLUE = (0, 0, 255, 255)


def png_bytes(color=RED, size=(8, 4)):
    buffer = io.BytesIO()
    Image.new('RGBA', size, color).save(buffer, format='PNG')
    return buffer.getvalue()


def animated_bytes(format, durations=(100, 200), size=(8, 4)):
    frames = [Image.new('RGBA', size, color) for color in (RED, BLUE)]
    buffer = io.BytesIO()
    extra = {'disposal': 2} if format == 'GIF' else {'lossless': True}
    frames[0].save(buffer, format=format, save_all=True, append_images=frames[1:],
                   duration=list(durations), loop=0, **extra)
    return buffer.getvalue()


def test_static_image_decodes_to_one_rgba_frame():
    emote = decode_emote(png_bytes())
    assert not emote.animated
    assert emote.frames[0].shape == (4, 8, 4)
    assert tuple(emote.frames[0][0, 0]) == RED


@pytest.mark.parametrize('format', ['GIF', 'WEBP'])
def test_animated_image_keeps_every_frame_and_its_timing(format):
    emote = decode_emote(animated_bytes(format))
    assert emote.animated
    assert len(emote.frames) == 2
    assert emote.durations == pytest.approx([0.1, 0.2])
    assert tuple(emote.frames[0][0, 0]) == RED
    assert tuple(emote.frames[1][0, 0]) == BLUE


def test_frame_is_chosen_by_time_and_loops():
    emote = decode_emote(animated_bytes('GIF'))
    assert emote.frame_index_at(0.0) == 0
    assert emote.frame_index_at(0.099) == 0
    assert emote.frame_index_at(0.1) == 1
    assert emote.frame_index_at(0.299) == 1
    assert emote.frame_index_at(0.3) == 0   # 0.3s loop
    assert emote.frame_index_at(3.15) == 1


def test_gif_frames_with_zero_delay_get_a_browser_like_default():
    emote = decode_emote(animated_bytes('GIF', durations=(0, 0)))
    assert emote.durations == pytest.approx([0.1, 0.1])


def test_resized_scales_every_frame():
    emote = decode_emote(animated_bytes('GIF')).resized(16, 8)
    assert [f.shape for f in emote.frames] == [(8, 16, 4), (8, 16, 4)]
    assert emote.durations == pytest.approx([0.1, 0.2])


def test_urls_per_provider():
    assert emote_urls(EmoteRef('twitch', '25')) == [
        'https://static-cdn.jtvnw.net/emoticons/v2/25/default/dark/2.0']
    assert emote_urls(EmoteRef('bttv', 'abc')) == ['https://cdn.betterttv.net/emote/abc/2x']
    assert emote_urls(EmoteRef('7tv', 'xyz')) == ['https://cdn.7tv.app/emote/xyz/2x.webp']
    # FFZ serves animated emotes from a separate path that 404s for static ones.
    assert emote_urls(EmoteRef('ffz', '9')) == [
        'https://cdn.frankerfacez.com/emote/9/animated/2',
        'https://cdn.frankerfacez.com/emote/9/2',
    ]


def make_store(tmp_path, responses):
    calls = []

    async def get_bytes(url):
        calls.append(url)
        result = responses.get(url)
        if result is None:
            raise LookupError(url)
        return result

    return EmoteStore(tmp_path, get_bytes), calls


def test_store_downloads_once_then_reads_from_disk(tmp_path):
    ref = EmoteRef('bttv', 'abc')
    url = 'https://cdn.betterttv.net/emote/abc/2x'
    store, calls = make_store(tmp_path, {url: png_bytes()})
    first = asyncio.run(store.get(ref))
    fresh_store, fresh_calls = make_store(tmp_path, {})
    second = asyncio.run(fresh_store.get(ref))
    assert calls == [url]
    assert fresh_calls == []
    assert np.array_equal(first.frames[0], second.frames[0])


def test_store_falls_back_to_the_next_url(tmp_path):
    store, calls = make_store(tmp_path, {'https://cdn.frankerfacez.com/emote/9/2': png_bytes()})
    emote = asyncio.run(store.get(EmoteRef('ffz', '9')))
    assert emote is not None
    assert len(calls) == 2


def test_store_returns_none_for_an_emote_that_cannot_be_loaded(tmp_path):
    store, _ = make_store(tmp_path, {'https://cdn.betterttv.net/emote/bad/2x': b'not an image'})
    assert asyncio.run(store.get(EmoteRef('bttv', 'gone'))) is None
    assert asyncio.run(store.get(EmoteRef('bttv', 'bad'))) is None
