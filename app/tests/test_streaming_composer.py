"""Runs real ffmpeg; skipped where it is not installed."""
import asyncio
import shutil
import subprocess

import numpy as np
import pytest

from vodloader.ffmpeg import StreamingComposer, VideoInfo
from vodloader.post.chat.frames import ChatFrames, Strip, batched_stream

pytestmark = pytest.mark.skipif(shutil.which('ffmpeg') is None, reason='ffmpeg is not installed')

FPS, SECONDS = 10, 2
VIDEO_W, VIDEO_H = 160, 120
OVERLAY_W, OVERLAY_H = 40, 30


@pytest.fixture
def source(tmp_path):
    path = tmp_path / 'in.mp4'
    subprocess.run(
        ['ffmpeg', '-loglevel', 'error', '-y',
         '-f', 'lavfi', '-i', f'color=c=black:s={VIDEO_W}x{VIDEO_H}:r={FPS}',
         '-f', 'lavfi', '-i', 'sine=frequency=440',
         '-t', str(SECONDS), '-c:v', 'libx264', '-preset', 'ultrafast', '-c:a', 'aac', str(path)],
        check=True)
    return path


def red_from_one_second():
    block = np.zeros((OVERLAY_H, OVERLAY_W, 4), dtype=np.uint8)
    block[:, :] = (255, 0, 0, 255)
    return ChatFrames([Strip(1.0, block)], OVERLAY_W, OVERLAY_H, message_duration=30.0)


def decode(path):
    raw = subprocess.run(
        ['ffmpeg', '-loglevel', 'error', '-i', str(path), '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
        check=True, capture_output=True).stdout
    return np.frombuffer(raw, dtype=np.uint8).reshape(-1, VIDEO_H, VIDEO_W, 3)


def test_batched_stream_delivers_every_frame_in_chunks():
    async def run():
        return [chunk async for chunk in batched_stream(red_from_one_second(), FPS, 20, batch_frames=8)]
    chunks = asyncio.run(run())
    frame_size = OVERLAY_W * OVERLAY_H * 4
    assert [len(c) // frame_size for c in chunks] == [8, 8, 4]
    assert sum(len(c) for c in chunks) == 20 * frame_size
    assert not any(chunks[0])                       # first 0.8s: nothing showing
    assert chunks[2][:4] == bytes((255, 0, 0, 255))  # after 1.6s: the red message


def test_raw_overlay_frames_are_composited_onto_the_video(source, tmp_path):
    output = tmp_path / 'out.mp4'
    total = FPS * SECONDS
    info = VideoInfo(width=VIDEO_W, height=VIDEO_H, frame_rate=float(FPS), duration=float(SECONDS), codec='h264')

    async def run():
        await StreamingComposer().compose_with_overlay(
            original_path=source, output_path=output, overlay_x=10, overlay_y=20,
            overlay_width=OVERLAY_W, overlay_height=OVERLAY_H,
            frame_generator=batched_stream(red_from_one_second(), FPS, total, batch_frames=7),
            total_frames=total, original_info=info, video_codec='libx264', preset='ultrafast')
    asyncio.run(run())

    video = decode(output)
    assert len(video) == total
    inside = video[:, 20 + OVERLAY_H // 2, 10 + OVERLAY_W // 2]
    outside = video[:, 5, 5]
    assert inside[2][0] < 40                        # 0.2s: overlay still empty, video shows through
    assert inside[15][0] > 200 and inside[15][1] < 60   # 1.5s: red message is on
    assert outside.max() < 40                       # the rest of the picture is untouched


def test_gpu_decode_and_overlay_give_the_same_picture(source, tmp_path):
    from vodloader.ffmpeg import gpu_composition_available
    if not gpu_composition_available():
        pytest.skip('no NVIDIA GPU usable by ffmpeg here')

    output = tmp_path / 'out.mp4'
    total = FPS * SECONDS
    info = VideoInfo(width=VIDEO_W, height=VIDEO_H, frame_rate=float(FPS), duration=float(SECONDS), codec='h264')

    async def run():
        await StreamingComposer().compose_with_overlay(
            original_path=source, output_path=output, overlay_x=10, overlay_y=20,
            overlay_width=OVERLAY_W, overlay_height=OVERLAY_H,
            frame_generator=batched_stream(red_from_one_second(), FPS, total, batch_frames=7),
            total_frames=total, original_info=info, gpu_filters=True)
    asyncio.run(run())

    video = decode(output)
    assert len(video) == total
    inside = video[:, 20 + OVERLAY_H // 2, 10 + OVERLAY_W // 2]
    assert inside[2][0] < 40
    assert inside[15][0] > 200 and inside[15][1] < 60
    assert video[:, 5, 5].max() < 40


def test_gpu_composition_keeps_every_frame_in_step_while_the_gpu_is_busy(source, tmp_path):
    """
    Frames handed from overlay_cuda straight to NVENC could be overwritten by
    later ones before they were encoded, when the GPU was under load. Several
    compositions at once provide the load.
    """
    from vodloader.ffmpeg import gpu_composition_available
    if not gpu_composition_available():
        pytest.skip('no NVIDIA GPU usable by ffmpeg here')

    total = FPS * SECONDS
    info = VideoInfo(width=VIDEO_W, height=VIDEO_H, frame_rate=float(FPS), duration=float(SECONDS), codec='h264')

    async def compose(output):
        await StreamingComposer().compose_with_overlay(
            original_path=source, output_path=output, overlay_x=10, overlay_y=20,
            overlay_width=OVERLAY_W, overlay_height=OVERLAY_H,
            frame_generator=batched_stream(red_from_one_second(), FPS, total, batch_frames=7),
            total_frames=total, original_info=info, gpu_filters=True)

    async def run():
        outputs = [tmp_path / f'out{n}.mp4' for n in range(12)]
        for start in range(0, len(outputs), 4):
            await asyncio.gather(*(compose(output) for output in outputs[start:start + 4]))
        return outputs

    expected = '.' * FPS + 'R' * (total - FPS)          # red from one second in, never before
    for output in asyncio.run(run()):
        red = decode(output)[:, 20 + OVERLAY_H // 2, 10 + OVERLAY_W // 2, 0]
        assert ''.join('R' if value > 128 else '.' for value in red) == expected
