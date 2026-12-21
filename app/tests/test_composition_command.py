import asyncio

import numpy as np
import pytest

from vodloader.ffmpeg import CompositionError, VideoInfo
from vodloader.ffmpeg.core import build_composition_command
from vodloader.models.ChannelConfig import ChannelConfig
from vodloader.post.chat import video_compositor
from vodloader.post.chat.frames import ChatFrames, Strip


def command(**overrides):
    options = dict(
        original_path='in.ts', output_path='out.mp4', overlay_x=20, overlay_y=30,
        overlay_width=300, overlay_height=400, frame_rate=30.0, has_audio=True,
        video_codec='hevc_nvenc', audio_codec='aac', preset='medium', crf=12, gpu_filters=False,
    )
    options.update(overrides)
    return build_composition_command(**options)


def value_after(cmd, flag):
    return cmd[cmd.index(flag) + 1]


def test_overlay_frames_are_read_as_raw_rgba_from_stdin():
    cmd = command()
    raw = cmd[cmd.index('rawvideo') - 1:]
    assert raw[:9] == ['-f', 'rawvideo', '-pix_fmt', 'rgba', '-s', '300x400', '-r', '30.0', '-i']
    assert raw[9] == '-'
    assert cmd[-1] == 'out.mp4'


def test_cpu_filters_decode_and_overlay_in_system_memory():
    cmd = command(gpu_filters=False)
    assert '-hwaccel' not in cmd
    assert value_after(cmd, '-filter_complex') == '[0:v][1:v]overlay=20:30:eof_action=pass[v]'
    assert cmd[cmd.index('out.mp4') - 2:-1] != [] and '-pix_fmt' in cmd[cmd.index('-filter_complex'):]


def test_gpu_filters_decode_and_blend_on_the_gpu():
    cmd = command(gpu_filters=True)
    # Decoded frames stay in GPU memory...
    assert cmd[cmd.index('-hwaccel'):cmd.index('-hwaccel') + 4] == [
        '-hwaccel', 'cuda', '-hwaccel_output_format', 'cuda']
    assert cmd.index('-hwaccel') < cmd.index('in.ts')
    # ...the small overlay is uploaded and blended there...
    graph = value_after(cmd, '-filter_complex')
    assert 'hwupload_cuda' in graph and 'overlay_cuda=20:30:eof_action=pass' in graph
    assert 'yuva420p' in graph                       # the overlay keeps its transparency
    # ...and the encoder is given what the graph produces, with no further conversion.
    assert '-pix_fmt' not in cmd[cmd.index('-filter_complex'):]


def test_gpu_frames_are_downloaded_before_they_reach_the_encoder():
    graph = value_after(command(gpu_filters=True), '-filter_complex')
    assert graph.endswith('overlay_cuda=20:30:eof_action=pass,hwdownload,format=yuv420p[v]')


def test_quality_flag_matches_the_encoder():
    assert value_after(command(video_codec='hevc_nvenc'), '-cq') == '12'
    assert value_after(command(video_codec='libx265'), '-crf') == '12'
    assert '-crf' not in command(video_codec='hevc_nvenc')


def test_video_without_audio_does_not_map_an_audio_stream():
    assert '0:a' not in command(has_audio=False)
    assert '0:a' in command(has_audio=True)


class FakeComposer:
    """Stands in for ffmpeg: records each attempt and fails the ones it is told to."""
    attempts = []
    fail_gpu = True

    async def compose_with_overlay(self, **kwargs):
        chunks = [chunk async for chunk in kwargs['frame_generator']]
        FakeComposer.attempts.append((kwargs['gpu_filters'], sum(len(c) for c in chunks)))
        if kwargs['gpu_filters'] and FakeComposer.fail_gpu:
            raise CompositionError('FFmpeg failed: cuda says no')


@pytest.fixture
def composing(monkeypatch, tmp_path):
    FakeComposer.attempts = []
    FakeComposer.fail_gpu = True
    monkeypatch.setattr(video_compositor, 'StreamingComposer', FakeComposer)

    def compose(gpu_available):
        monkeypatch.setattr(video_compositor, 'gpu_composition_available', lambda: gpu_available)
        chat = ChatFrames([Strip(0.0, np.zeros((4, 10, 4), dtype=np.uint8))], 10, 20, 30.0)
        info = VideoInfo(width=640, height=480, frame_rate=10.0, duration=2.0, codec='h264')
        asyncio.run(video_compositor.composite_videos(
            tmp_path / 'in.ts', tmp_path / 'out.mp4', ChannelConfig(id=1), chat, info))
        return FakeComposer.attempts
    return compose


ALL_FRAMES = 20 * 10 * 20 * 4


def test_gpu_composition_is_used_when_available(composing):
    FakeComposer.fail_gpu = False
    assert composing(gpu_available=True) == [(True, ALL_FRAMES)]


def test_failed_gpu_composition_is_retried_on_the_cpu_with_every_frame(composing):
    assert composing(gpu_available=True) == [(True, ALL_FRAMES), (False, ALL_FRAMES)]


def test_cpu_composition_is_used_when_the_gpu_is_not_available(composing):
    assert composing(gpu_available=False) == [(False, ALL_FRAMES)]
