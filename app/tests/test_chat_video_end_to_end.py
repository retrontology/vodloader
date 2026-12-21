"""
The whole overlay path on a tiny video: stored messages -> browser layout ->
frames -> ffmpeg. Needs Chromium and ffmpeg; skipped where either is missing.
"""
import asyncio
import io
import shutil
import subprocess
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest
from PIL import Image

from vodloader.emotes.images import EmoteStore
from vodloader.ffmpeg import probe_video
from vodloader.models import Message
from vodloader.models.ChannelConfig import ChannelConfig
from vodloader.post.chat.overlay import build_chat_frames, chat_lines
from vodloader.post.chat.video_compositor import composite_videos, overlay_dimensions

playwright_api = pytest.importorskip('playwright.async_api')
pytestmark = pytest.mark.skipif(shutil.which('ffmpeg') is None, reason='ffmpeg is not installed')

FPS, SECONDS, VIDEO_W, VIDEO_H = 10, 4, 640, 480
START = datetime(2026, 1, 1, tzinfo=timezone.utc)
GREEN = (0, 255, 0, 255)
MAGENTA = (255, 0, 255, 255)


def animated_emote():
    frames = [Image.new('RGBA', (56, 56), colour) for colour in (GREEN, MAGENTA)]
    buffer = io.BytesIO()
    frames[0].save(buffer, format='GIF', save_all=True, append_images=frames[1:],
                   duration=[500, 500], loop=0, disposal=2)
    return buffer.getvalue()


def message(seconds, content, **overrides):
    fields = dict(
        id=f'm{seconds}', content=content, channel=42, display_name='someone',
        badge_info=None, badges=None, color='#ffffff', emotes=None,
        first_message=False, flags=None, moderator=False, returning_chatter=False,
        subscriber=False, timestamp=START + timedelta(seconds=seconds),
        turbo=False, user_id=7, user_type=None,
    )
    fields.update(overrides)
    return Message(**fields)


def test_chat_with_an_animated_emote_ends_up_in_the_video(tmp_path):
    source, output = tmp_path / 'in.mp4', tmp_path / 'out.mp4'
    subprocess.run(
        ['ffmpeg', '-loglevel', 'error', '-y',
         '-f', 'lavfi', '-i', f'color=c=black:s={VIDEO_W}x{VIDEO_H}:r={FPS}',
         '-f', 'lavfi', '-i', 'sine=frequency=440', '-t', str(SECONDS),
         '-c:v', 'libx264', '-preset', 'ultrafast', '-c:a', 'aac', str(source)],
        check=True)

    async def get_bytes(url):
        assert url == 'https://cdn.betterttv.net/emote/b1/2x'
        return animated_emote()

    async def run():
        try:
            async with playwright_api.async_playwright() as playwright:
                await (await playwright.chromium.launch(args=['--no-sandbox'])).close()
        except Exception as e:
            pytest.skip(f'Chromium is not available: {e}')

        config = ChannelConfig(id=42)
        info = await probe_video(source)
        width, height = overlay_dimensions(config, info)
        messages = [message(2, 'look catJAM', third_party_emotes='bttv:b1:5-10')]
        lines = chat_lines(messages, START, info.duration)
        chat = await build_chat_frames(lines, config, width, height, EmoteStore(tmp_path / 'emotes', get_bytes))
        await composite_videos(source, output, config, chat, info)
        return config, width, height

    config, width, height = asyncio.run(run())

    raw = subprocess.run(
        ['ffmpeg', '-loglevel', 'error', '-i', str(output), '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
        check=True, capture_output=True).stdout
    video = np.frombuffer(raw, dtype=np.uint8).reshape(-1, VIDEO_H, VIDEO_W, 3).astype(int)
    assert len(video) == FPS * SECONDS

    def count(frame, colour):
        r, g, b = colour[:3]
        close = (abs(frame[..., 0] - r) < 60) & (abs(frame[..., 1] - g) < 60) & (abs(frame[..., 2] - b) < 60)
        return int(close.sum())

    padding = config.get_chat_padding()
    overlay = video[:, padding:padding + height, padding:padding + width]

    assert overlay[15].max() < 40                      # 1.5s: before the message, nothing drawn
    assert count(overlay[21], (255, 255, 255)) > 20    # 2.1s: white chat text is on screen
    assert count(overlay[21], GREEN) > 300             # ...with the emote's first frame
    assert count(overlay[21], MAGENTA) == 0
    assert count(overlay[27], MAGENTA) > 300           # 2.7s: the emote has moved to its second frame
    assert count(overlay[27], GREEN) == 0
    assert count(overlay[32], GREEN) > 300             # 3.2s: and looped back
    outside = video[:, padding + height + 5:, :]
    assert outside.max() < 40                          # nothing drawn outside the overlay
