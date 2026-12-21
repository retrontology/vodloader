import asyncio
from datetime import datetime

from vodloader.models import ChannelConfig, VideoFile, YouTubeUpload, initialize_models
from vodloader.post import transcoding


def process_one_video(monkeypatch, tmp_path, fail=False, **config):
    """Run the transcode listener over one video, with the transcode itself replaced."""
    async def fake_transcode(video, cancellation_event=None):
        if fail:
            raise RuntimeError('ffmpeg fell over')
        video.transcode_path = tmp_path / 'a.mp4'
        await video.save()

    async def run():
        monkeypatch.setattr(transcoding, 'transcode', fake_transcode)
        monkeypatch.setattr(transcoding, 'transcode_queue', asyncio.Queue())
        await initialize_models()
        await ChannelConfig(id=1, **config).save()
        video = VideoFile(id='v1', stream=10, channel=1, quality='best', path=tmp_path / 'a.ts',
                          started_at=datetime(2026, 12, 20), ended_at=datetime(2026, 12, 20, 2))
        await video.save()
        listener = asyncio.create_task(transcoding.transcode_listener())
        await transcoding.transcode_queue.put(video)
        await asyncio.wait_for(transcoding.transcode_queue.join(), timeout=5)
        listener.cancel()
        await asyncio.gather(listener, return_exceptions=True)
        return await YouTubeUpload.get(id='v1')
    return asyncio.run(run())


def test_a_processed_video_is_queued_for_upload(db_path, tmp_path, monkeypatch):
    upload = process_one_video(monkeypatch, tmp_path, enable_youtube_upload=True)
    assert upload is not None and upload.status == 'queued'


def test_a_processed_video_is_not_queued_when_the_channel_does_not_upload(db_path, tmp_path, monkeypatch):
    assert process_one_video(monkeypatch, tmp_path) is None


def test_a_video_that_failed_processing_is_not_queued(db_path, tmp_path, monkeypatch):
    assert process_one_video(monkeypatch, tmp_path, fail=True, enable_youtube_upload=True) is None
