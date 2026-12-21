"""
Video compositor for chat overlay composition.

This module composites original stream videos with their chat overlay using
the unified FFmpeg interface, with configurable positioning.
"""

import asyncio
import logging
import time
from pathlib import Path
from typing import Dict, Tuple, Optional, AsyncGenerator

from vodloader.models.ChannelConfig import ChannelConfig
from vodloader.ffmpeg import (
    probe_video, StreamingComposer, calculate_overlay_position, VideoInfo, CompositionError,
    gpu_composition_available,
)
from .frames import ChatFrames, batched_stream

logger = logging.getLogger('vodloader.post.chat.video_compositor')


class VideoCompositionError(Exception):
    """Raised when video composition fails."""
    pass


class FrameRateMismatchError(VideoCompositionError):
    """Raised when video frame rates don't match."""
    pass


async def get_video_info(video_path: Path) -> VideoInfo:
    """
    Get video metadata including frame rate, dimensions, and duration.
    
    Args:
        video_path: Path to the video file
        
    Returns:
        VideoInfo object containing metadata
        
    Raises:
        VideoCompositionError: If video info cannot be retrieved
    """
    try:
        return await probe_video(video_path)
    except Exception as e:
        raise VideoCompositionError(f"Failed to get video info for {video_path}: {e}")


# Note: calculate_overlay_position is now imported from vodloader.ffmpeg


async def composite_videos(
    original_path: Path,
    output_path: Path,
    config: ChannelConfig,
    chat_frames: ChatFrames,
    original_info: VideoInfo,
    cancellation_event: Optional[asyncio.Event] = None,
) -> None:
    """
    Composite the original video with its chat overlay.

    Args:
        original_path: Path to the original video file
        output_path: Path where the composite video will be saved
        config: Channel configuration containing overlay position settings
        chat_frames: Builds the overlay frame for any moment of the video
        original_info: Metadata of the original video
        cancellation_event: Event to signal cancellation

    Raises:
        VideoCompositionError: If composition fails
        asyncio.CancelledError: If operation is cancelled
    """
    logger.info(f"Starting streaming video composition: {original_path} -> {output_path}")

    try:
        position = config.get_chat_position()
        padding = config.get_chat_padding()
        overlay_x, overlay_y = calculate_overlay_position(
            original_info.width,
            original_info.height,
            chat_frames.width,
            chat_frames.height,
            position,
            padding
        )
        total_frames = int(original_info.duration * original_info.frame_rate)

        logger.info(
            f"Streaming overlay: {chat_frames.width}x{chat_frames.height} at ({overlay_x}, {overlay_y}) "
            f"with position='{position}' and padding={padding}px, {total_frames} frames"
        )

        async def compose(gpu_filters: bool) -> None:
            await StreamingComposer().compose_with_overlay(
                original_path=original_path,
                output_path=output_path,
                overlay_x=overlay_x,
                overlay_y=overlay_y,
                overlay_width=chat_frames.width,
                overlay_height=chat_frames.height,
                # A fresh stream per attempt, so a retry starts from frame 0.
                frame_generator=batched_stream(chat_frames, original_info.frame_rate, total_frames),
                total_frames=total_frames,
                original_info=original_info,
                crf=12,  # High quality for chat overlays
                cancellation_event=cancellation_event,
                gpu_filters=gpu_filters,
            )

        # Decode and overlay on the GPU when it can, to leave the CPU free.
        # A source the GPU cannot decode fails there, so fall back to the CPU.
        if gpu_composition_available():
            try:
                await compose(gpu_filters=True)
            except CompositionError as e:
                logger.warning(f"GPU composition failed, retrying on the CPU: {e}")
                await compose(gpu_filters=False)
        else:
            await compose(gpu_filters=False)

        logger.info(f"Successfully composed video with streaming overlay: {output_path}")

    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.error(f"Streaming composition failed: {e}")
        raise VideoCompositionError(f"Streaming composition failed: {e}") from e


def overlay_dimensions(config: ChannelConfig, original_info: VideoInfo) -> Tuple[int, int]:
    """Width and height of the chat overlay for a video."""
    from vodloader.ffmpeg.utils import calculate_overlay_dimensions

    return calculate_overlay_dimensions(
        video_width=original_info.width,
        video_height=original_info.height,
        overlay_width=config.get_chat_overlay_width(),
        overlay_height=config.get_chat_overlay_height()
    )


async def verify_composition_requirements(
    original_path: Path,
    output_path: Path
) -> None:
    """
    Verify requirements for streaming composition.
    
    Args:
        original_path: Path to the original video file
        output_path: Path where the composite video will be saved
        
    Raises:
        VideoCompositionError: If requirements are not met
    """
    # Check input file exists
    if not original_path.exists():
        raise VideoCompositionError(f"Original video file not found: {original_path}")
    
    # Check output directory exists
    output_path.parent.mkdir(parents=True, exist_ok=True)
    
    # Check file size is reasonable
    original_size = original_path.stat().st_size
    
    if original_size == 0:
        raise VideoCompositionError(f"Original video file is empty: {original_path}")
    
    logger.info(f"Streaming composition requirements verified - Original: {original_size / (1024*1024):.1f}MB")