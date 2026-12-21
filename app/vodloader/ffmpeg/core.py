"""
Core FFmpeg functionality with unified interface.
"""

import ffmpeg
import asyncio
import collections
import subprocess
import logging
from functools import lru_cache
from pathlib import Path
from typing import Dict, Any, Optional, List, AsyncGenerator, Union
from dataclasses import dataclass

logger = logging.getLogger('vodloader.ffmpeg')


class FFmpegError(Exception):
    """Base exception for FFmpeg operations."""
    pass


class ProbeError(FFmpegError):
    """Raised when video probing fails."""
    pass


class TranscodeError(FFmpegError):
    """Raised when transcoding fails."""
    pass


class CompositionError(FFmpegError):
    """Raised when video composition fails."""
    pass


def _is_ffmpeg_encoder_available(encoder_name: str) -> bool:
    """Check whether a specific ffmpeg encoder is available."""
    try:
        result = subprocess.run(
            ['ffmpeg', '-hide_banner', '-encoders'],
            capture_output=True,
            text=True,
            check=False
        )
    except FileNotFoundError:
        logger.warning("ffmpeg binary not found while checking encoders")
        return False
    except Exception as e:
        logger.warning(f"Failed to check ffmpeg encoders: {e}")
        return False

    output = f"{result.stdout}\n{result.stderr}"
    for line in output.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[1] == encoder_name:
            return True

    return False


def _is_ffmpeg_nvenc_usable() -> bool:
    """
    Verify NVENC works at runtime, not just that encoder is listed.

    Some environments (especially containers) expose `hevc_nvenc` in
    `ffmpeg -encoders` but fail at encode time due to missing GPU runtime.
    """
    if not _is_ffmpeg_encoder_available('hevc_nvenc'):
        return False

    test_cmd = [
        'ffmpeg',
        '-hide_banner',
        '-loglevel', 'error',
        '-f', 'lavfi',
        # Use a conservative valid frame size for broad NVENC compatibility.
        '-i', 'color=size=640x360:rate=1:color=black',
        '-frames:v', '1',
        '-an',
        '-c:v', 'hevc_nvenc',
        '-f', 'null',
        '-'
    ]

    try:
        result = subprocess.run(
            test_cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=15
        )
    except Exception as e:
        logger.warning(f"Failed NVENC runtime check: {e}")
        return False

    if result.returncode == 0:
        return True

    error_output = (result.stderr or result.stdout or "").strip()
    if error_output:
        logger.warning(f"NVENC encoder detected but unusable, falling back to CPU: {error_output}")
    else:
        logger.warning("NVENC encoder detected but unusable, falling back to CPU")
    return False


@lru_cache(maxsize=1)
def _select_chat_h265_encoder() -> str:
    """Select preferred H.265 encoder for chat composition."""
    if _is_ffmpeg_nvenc_usable():
        logger.info("Using hardware H.265 encoder for chat composition: hevc_nvenc")
        return 'hevc_nvenc'

    logger.info("Using CPU H.265 encoder for chat composition: libx265")
    return 'libx265'


@lru_cache(maxsize=1)
def gpu_composition_available() -> bool:
    """
    Whether ffmpeg can decode, overlay and encode entirely on an NVIDIA GPU.

    Checked by running the same kind of filter graph on one blank frame,
    because a build can list the CUDA filters and still fail to use them
    (no GPU in the container, driver mismatch).
    """
    if not _is_ffmpeg_nvenc_usable():
        return False

    test_cmd = [
        'ffmpeg', '-hide_banner', '-loglevel', 'error',
        '-f', 'lavfi', '-i', 'color=size=640x360:rate=1:color=black',
        '-f', 'lavfi', '-i', 'color=size=64x64:rate=1:color=white',
        '-filter_complex',
        '[0:v]format=yuv420p,hwupload_cuda[base];'
        '[1:v]format=yuva420p,hwupload_cuda[ov];'
        '[base][ov]overlay_cuda=8:8,hwdownload,format=yuv420p[v]',
        '-map', '[v]', '-frames:v', '1', '-an', '-c:v', 'hevc_nvenc', '-f', 'null', '-',
    ]
    try:
        result = subprocess.run(test_cmd, capture_output=True, text=True, check=False, timeout=30)
    except Exception as e:
        logger.warning(f"Failed GPU composition check: {e}")
        return False

    if result.returncode == 0:
        logger.info("GPU decode and overlay are available for chat composition")
        return True
    logger.warning(
        "GPU decode and overlay are not usable, composing on the CPU: "
        f"{(result.stderr or '').strip()[-500:]}"
    )
    return False


def build_composition_command(
    original_path: Union[str, Path],
    output_path: Union[str, Path],
    overlay_x: int,
    overlay_y: int,
    overlay_width: int,
    overlay_height: int,
    frame_rate: float,
    has_audio: bool,
    video_codec: str,
    audio_codec: str,
    preset: str,
    crf: int,
    gpu_filters: bool,
) -> List[str]:
    """
    The ffmpeg command that overlays raw RGBA frames from stdin onto a video.

    With gpu_filters the video is decoded by NVDEC and blended by overlay_cuda,
    which costs well under half the CPU of doing the decode and blend in
    software. Only the small overlay frames are converted on the CPU and
    uploaded.

    The blended frame is downloaded before it goes to the encoder. Passing the
    GPU frame straight to NVENC is not safe: with the GPU under load, frames
    were overwritten by later ones before they had been encoded, so the
    overlay showed up to several frames early. The download waits for the
    blend to finish and gives the encoder its own copy.
    """
    if gpu_filters:
        decode_args = ['-hwaccel', 'cuda', '-hwaccel_output_format', 'cuda']
        # overlay_cuda needs a planar YUV base to blend an overlay with alpha.
        graph = (
            '[0:v]scale_cuda=format=yuv420p[base];'
            '[1:v]format=yuva420p,hwupload_cuda[ov];'
            f'[base][ov]overlay_cuda={overlay_x}:{overlay_y}:eof_action=pass,'
            'hwdownload,format=yuv420p[v]'
        )
        pixel_format_args: List[str] = []
    else:
        decode_args = []
        graph = f'[0:v][1:v]overlay={overlay_x}:{overlay_y}:eof_action=pass[v]'
        pixel_format_args = ['-pix_fmt', 'yuv420p']

    # NVENC uses CQ instead of CRF.
    quality_args = ['-cq', str(crf)] if video_codec.endswith('_nvenc') else ['-crf', str(crf)]

    return [
        'ffmpeg', '-y', '-hide_banner', '-nostats',
        # Original video input
        *decode_args,
        '-i', str(original_path),
        # Overlay frames input (streaming, uncompressed)
        '-f', 'rawvideo',
        '-pix_fmt', 'rgba',
        '-s', f'{overlay_width}x{overlay_height}',
        '-r', str(frame_rate),
        '-i', '-',  # Read from stdin
        '-filter_complex', graph,
        '-map', '[v]',
        *(['-map', '0:a'] if has_audio else []),
        '-vcodec', video_codec,
        '-acodec', audio_codec,
        '-preset', preset,
        *pixel_format_args,
        *quality_args,
        str(output_path)
    ]


@dataclass
class VideoInfo:
    """Container for video metadata."""
    width: int
    height: int
    frame_rate: float
    duration: float
    codec: str
    bitrate: Optional[int] = None
    has_audio: bool = True
    
    @property
    def aspect_ratio(self) -> float:
        """Calculate aspect ratio."""
        return self.width / self.height if self.height > 0 else 0
    
    @property
    def resolution_string(self) -> str:
        """Get resolution as string."""
        return f"{self.width}x{self.height}"


async def probe_video(video_path: Union[str, Path]) -> VideoInfo:
    """
    Probe video file for metadata using ffmpeg-python.
    
    Args:
        video_path: Path to video file
        
    Returns:
        VideoInfo object with metadata
        
    Raises:
        ProbeError: If probing fails
    """
    try:
        loop = asyncio.get_event_loop()
        
        def _probe():
            return ffmpeg.probe(str(video_path))
        
        probe_data = await loop.run_in_executor(None, _probe)
        
        # Find video and audio streams
        video_stream = None
        audio_stream = None
        
        for stream in probe_data['streams']:
            if stream['codec_type'] == 'video' and video_stream is None:
                video_stream = stream
            elif stream['codec_type'] == 'audio' and audio_stream is None:
                audio_stream = stream
        
        if not video_stream:
            raise ProbeError(f"No video stream found in {video_path}")
        
        # Parse frame rate
        frame_rate_str = video_stream.get('r_frame_rate', '30/1')
        if '/' in frame_rate_str:
            num, den = frame_rate_str.split('/')
            frame_rate = float(num) / float(den) if float(den) != 0 else 30.0
        else:
            frame_rate = float(frame_rate_str)
        
        # Extract bitrate if available
        bitrate = None
        if 'bit_rate' in video_stream:
            bitrate = int(video_stream['bit_rate'])
        
        return VideoInfo(
            width=int(video_stream['width']),
            height=int(video_stream['height']),
            frame_rate=frame_rate,
            duration=float(video_stream.get('duration', 0)),
            codec=video_stream.get('codec_name', 'unknown'),
            bitrate=bitrate,
            has_audio=audio_stream is not None
        )
        
    except Exception as e:
        raise ProbeError(f"Failed to probe {video_path}: {e}") from e


async def transcode_video(
    input_path: Union[str, Path],
    output_path: Union[str, Path],
    video_codec: str = 'copy',
    audio_codec: str = 'copy',
    preset: Optional[str] = None,
    crf: Optional[int] = None,
    additional_args: Optional[List[str]] = None,
    cancellation_event: Optional[asyncio.Event] = None
) -> Path:
    """
    Transcode video using ffmpeg-python for simple operations.
    
    Args:
        input_path: Input video path
        output_path: Output video path
        video_codec: Video codec to use
        audio_codec: Audio codec to use
        preset: Encoding preset
        crf: Constant rate factor for quality
        additional_args: Additional ffmpeg arguments
        cancellation_event: Event to signal cancellation
        
    Returns:
        Path to transcoded file
        
    Raises:
        TranscodeError: If transcoding fails
        asyncio.CancelledError: If operation is cancelled
    """
    try:
        # Check for cancellation before starting
        if cancellation_event and cancellation_event.is_set():
            raise asyncio.CancelledError("Transcoding cancelled before starting")
        
        loop = asyncio.get_event_loop()
        
        def _transcode():
            # Check for cancellation in the executor
            if cancellation_event and cancellation_event.is_set():
                raise asyncio.CancelledError("Transcoding cancelled")
                
            stream = ffmpeg.input(str(input_path))
            
            # Build output arguments
            output_args = {}
            if video_codec:
                output_args['vcodec'] = video_codec
            if audio_codec:
                output_args['acodec'] = audio_codec
            if preset:
                output_args['preset'] = preset
            if crf is not None:
                output_args['crf'] = crf
            
            stream = ffmpeg.output(stream, str(output_path), **output_args)
            stream = ffmpeg.overwrite_output(stream)
            
            # Add additional arguments if provided
            if additional_args:
                for i in range(0, len(additional_args), 2):
                    if i + 1 < len(additional_args):
                        stream = stream.option(additional_args[i], additional_args[i + 1])
                    else:
                        stream = stream.option(additional_args[i])
            
            ffmpeg.run(stream, quiet=True)
        
        # Run with cancellation support
        if cancellation_event:
            # Create a task that can be cancelled
            transcode_task = loop.run_in_executor(None, _transcode)
            
            # Wait for either completion or cancellation
            done, pending = await asyncio.wait(
                [transcode_task, asyncio.create_task(cancellation_event.wait())],
                return_when=asyncio.FIRST_COMPLETED
            )
            
            # Cancel pending tasks
            for task in pending:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            
            # Check if cancellation was requested
            if cancellation_event.is_set():
                logger.info(f"Transcoding cancelled for {input_path}")
                raise asyncio.CancelledError("Transcoding cancelled")
            
            # Get the result from the completed transcode task
            await transcode_task
        else:
            await loop.run_in_executor(None, _transcode)
        
        output_path = Path(output_path)
        if not output_path.exists():
            raise TranscodeError(f"Output file was not created: {output_path}")
        
        logger.info(f"Successfully transcoded {input_path} -> {output_path}")
        return output_path
        
    except asyncio.CancelledError:
        logger.info(f"Transcoding cancelled for {input_path}")
        # Clean up partial output file if it exists
        output_path = Path(output_path)
        if output_path.exists():
            try:
                output_path.unlink()
                logger.info(f"Cleaned up partial transcode file: {output_path}")
            except Exception as cleanup_error:
                logger.error(f"Failed to cleanup partial transcode file: {cleanup_error}")
        raise
    except Exception as e:
        raise TranscodeError(f"Failed to transcode {input_path}: {e}") from e


class StreamingComposer:
    """
    Handles streaming video composition using subprocess for optimal performance.
    """
    
    def __init__(self):
        self.process: Optional[asyncio.subprocess.Process] = None
        self._composition_start_time: Optional[float] = None
        self._stderr_task: Optional[asyncio.Task] = None
        self._stderr_tail: collections.deque = collections.deque(maxlen=200)
    
    async def compose_with_overlay(
        self,
        original_path: Union[str, Path],
        output_path: Union[str, Path],
        overlay_x: int,
        overlay_y: int,
        overlay_width: int,
        overlay_height: int,
        frame_generator: AsyncGenerator[bytes, None],
        total_frames: int,
        original_info: VideoInfo,
        video_codec: Optional[str] = None,
        audio_codec: str = 'aac',
        preset: str = 'medium',
        crf: int = 12,
        cancellation_event: Optional[asyncio.Event] = None,
        gpu_filters: Optional[bool] = None,
    ) -> Path:
        """
        Compose video with streaming overlay frames.
        
        Args:
            original_path: Path to original video
            output_path: Path for output video
            overlay_x: X position for overlay
            overlay_y: Y position for overlay
            overlay_width: Width of the overlay frames in pixels
            overlay_height: Height of the overlay frames in pixels
            frame_generator: Async generator yielding raw RGBA overlay frames,
                one per video frame, in chunks of any size
            total_frames: Total number of frames to process
            original_info: Original video information
            video_codec: Video codec for output (auto-selects H.265 when omitted)
            audio_codec: Audio codec for output
            preset: Encoding preset
            crf: Constant rate factor
            cancellation_event: Event to signal cancellation
            gpu_filters: Decode and overlay on the GPU. Chosen automatically
                when omitted: on if the encoder is NVENC and CUDA filters work.
            
        Returns:
            Path to composed video
            
        Raises:
            CompositionError: If composition fails
            asyncio.CancelledError: If operation is cancelled
        """
        import time
        
        # Check for cancellation before starting
        if cancellation_event and cancellation_event.is_set():
            raise asyncio.CancelledError("Composition cancelled before starting")
        
        self._composition_start_time = time.time()
        
        try:
            selected_video_codec = video_codec or _select_chat_h265_encoder()
            if gpu_filters is None:
                gpu_filters = selected_video_codec.endswith('_nvenc') and gpu_composition_available()

            cmd = build_composition_command(
                original_path=original_path,
                output_path=output_path,
                overlay_x=overlay_x,
                overlay_y=overlay_y,
                overlay_width=overlay_width,
                overlay_height=overlay_height,
                frame_rate=original_info.frame_rate,
                has_audio=original_info.has_audio,
                video_codec=selected_video_codec,
                audio_codec=audio_codec,
                preset=preset,
                crf=crf,
                gpu_filters=gpu_filters,
            )
            logger.info(
                f"Composing with {selected_video_codec}, "
                f"{'GPU' if gpu_filters else 'CPU'} decode and overlay"
            )
            
            logger.debug(f"Starting streaming composition: {' '.join(cmd)}")
            
            # Start process. stderr must be drained continuously while frames
            # are streamed: if it is left unread, ffmpeg blocks writing to a
            # full stderr pipe, stops reading stdin, and drain() hangs forever.
            self.process = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE
            )
            self._stderr_tail.clear()
            self._stderr_task = asyncio.create_task(self._drain_stderr(self.process.stderr))
            
            # Stream frames with cancellation support
            await self._stream_frames(
                frame_generator, total_frames, overlay_width * overlay_height * 4, cancellation_event
            )
            
            # Wait for completion with cancellation support
            if cancellation_event:
                # Create tasks for both process completion and cancellation
                process_task = asyncio.create_task(self.process.wait())
                cancellation_task = asyncio.create_task(cancellation_event.wait())
                
                done, pending = await asyncio.wait(
                    [process_task, cancellation_task],
                    return_when=asyncio.FIRST_COMPLETED
                )
                
                # Cancel pending tasks
                for task in pending:
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass
                
                # Check if cancellation was requested
                if cancellation_event.is_set():
                    logger.info("Composition cancelled during processing")
                    await self._cleanup_process()
                    raise asyncio.CancelledError("Composition cancelled")
                
                await process_task
            else:
                await self.process.wait()
            
            await self._stderr_task
            
            if self.process.returncode != 0:
                error_msg = self._stderr_text() or "Unknown error"
                raise CompositionError(f"FFmpeg failed: {error_msg}")
            
            # Verify output
            output_path = Path(output_path)
            if not output_path.exists() or output_path.stat().st_size == 0:
                raise CompositionError(f"Output file not created or empty: {output_path}")
            
            duration = time.time() - self._composition_start_time
            size_mb = output_path.stat().st_size / (1024 * 1024)
            
            logger.info(f"Composition completed: {size_mb:.1f}MB in {duration:.1f}s")
            return output_path
            
        except asyncio.CancelledError:
            logger.info("Composition cancelled")
            await self._cleanup_process()
            # Clean up partial output file
            output_path = Path(output_path)
            if output_path.exists():
                try:
                    output_path.unlink()
                    logger.info(f"Cleaned up partial composition file: {output_path}")
                except Exception as cleanup_error:
                    logger.error(f"Failed to cleanup partial composition file: {cleanup_error}")
            raise
        except CompositionError:
            await self._cleanup_process()
            raise
        except Exception as e:
            await self._cleanup_process()
            stderr_text = self._stderr_text()
            detail = f"\nffmpeg stderr:\n{stderr_text}" if stderr_text else ""
            raise CompositionError(f"Streaming composition failed: {e}{detail}") from e
        finally:
            if self._stderr_task and not self._stderr_task.done():
                self._stderr_task.cancel()
                try:
                    await self._stderr_task
                except asyncio.CancelledError:
                    pass
            self._stderr_task = None
            self.process = None
    
    async def _drain_stderr(self, stream: asyncio.StreamReader) -> None:
        """Read ffmpeg stderr until EOF, keeping the last lines for error reporting."""
        # Read raw chunks rather than readline(): readline() raises on lines
        # over the StreamReader limit, which would stop draining and bring the
        # deadlock back.
        pending = b''
        while True:
            chunk = await stream.read(65536)
            if not chunk:
                if pending:
                    self._stderr_tail.append(pending.decode(errors='replace').rstrip())
                return
            *lines, pending = (pending + chunk).replace(b'\r', b'\n').split(b'\n')
            pending = pending[-65536:]
            for line in lines:
                if line.strip():
                    self._stderr_tail.append(line.decode(errors='replace').rstrip())
    
    def _stderr_text(self) -> str:
        return "\n".join(self._stderr_tail)
    
    async def _stream_frames(
        self,
        frame_generator: AsyncGenerator[bytes, None],
        total_frames: int,
        frame_size: int,
        cancellation_event: Optional[asyncio.Event] = None
    ) -> None:
        """Stream raw frame chunks to ffmpeg process with cancellation support."""
        frame_count = 0
        bytes_sent = 0
        next_progress = max(1, total_frames // 10)
        
        try:
            async for frame_bytes in frame_generator:
                # Check for cancellation during frame streaming
                if cancellation_event and cancellation_event.is_set():
                    logger.info(f"Frame streaming cancelled after {frame_count} frames")
                    raise asyncio.CancelledError("Frame streaming cancelled")
                
                if self.process and self.process.stdin:
                    self.process.stdin.write(frame_bytes)
                    await self.process.stdin.drain()
                
                bytes_sent += len(frame_bytes)
                frame_count = bytes_sent // frame_size
                
                # Log progress roughly every 10%
                if total_frames > 100 and frame_count >= next_progress:
                    self._log_progress(frame_count, total_frames)
                    next_progress = (frame_count // max(1, total_frames // 10) + 1) * max(1, total_frames // 10)
            
            # Close stdin
            if self.process and self.process.stdin:
                self.process.stdin.close()
                await self.process.stdin.wait_closed()
            
            logger.info(f"Streamed {frame_count} frames to composition")
            
        except asyncio.CancelledError:
            logger.info(f"Frame streaming cancelled after {frame_count} frames")
            raise
        except Exception as e:
            logger.error(f"Error streaming frames: {e}")
            raise
    
    def _log_progress(self, frame_count: int, total_frames: int) -> None:
        """Log composition progress."""
        import time
        
        if not self._composition_start_time:
            return
        
        progress = (frame_count / total_frames) * 100
        elapsed = time.time() - self._composition_start_time
        estimated_total = elapsed / frame_count * total_frames
        remaining = estimated_total - elapsed
        
        logger.info(
            f"Composition progress: {progress:.1f}% "
            f"({frame_count}/{total_frames} frames, ~{remaining:.0f}s remaining)"
        )
    
    async def _cleanup_process(self) -> None:
        """Clean up ffmpeg process."""
        if self.process and self.process.returncode is None:
            self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                self.process.kill()
                await self.process.wait()
    
    async def cancel(self) -> None:
        """Cancel ongoing composition."""
        logger.info("Cancelling streaming composition")
        await self._cleanup_process()


async def create_filter_complex_video(
    input_path: Union[str, Path],
    output_path: Union[str, Path],
    filter_complex: str,
    input_args: Optional[List[str]] = None,
    output_args: Optional[List[str]] = None
) -> Path:
    """
    Create video with complex filter using subprocess for advanced operations.
    
    Args:
        input_path: Input video path
        output_path: Output video path
        filter_complex: FFmpeg filter complex string
        input_args: Additional input arguments
        output_args: Additional output arguments
        
    Returns:
        Path to output video
        
    Raises:
        FFmpegError: If operation fails
    """
    try:
        cmd = ['ffmpeg', '-y']
        
        # Add input arguments
        if input_args:
            cmd.extend(input_args)
        
        cmd.extend(['-i', str(input_path)])
        
        # Add filter complex
        cmd.extend(['-filter_complex', filter_complex])
        
        # Add output arguments
        if output_args:
            cmd.extend(output_args)
        
        cmd.append(str(output_path))
        
        logger.debug(f"Running filter complex: {' '.join(cmd)}")
        
        # Run process
        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )
        
        stdout, stderr = await process.communicate()
        
        if process.returncode != 0:
            error_msg = stderr.decode() if stderr else "Unknown error"
            raise FFmpegError(f"Filter complex failed: {error_msg}")
        
        output_path = Path(output_path)
        if not output_path.exists():
            raise FFmpegError(f"Output file not created: {output_path}")
        
        logger.info(f"Filter complex completed: {output_path}")
        return output_path
        
    except Exception as e:
        raise FFmpegError(f"Filter complex operation failed: {e}") from e