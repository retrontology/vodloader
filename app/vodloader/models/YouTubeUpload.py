from datetime import datetime, timezone
from typing import List, Optional, Self

from vodloader.database import get_db
from vodloader.models import BaseModel, VideoFile

QUEUED = 'queued'            # waiting its turn
UPLOADING = 'uploading'      # an upload session is open; session_url resumes it
FINISHING = 'finishing'      # on YouTube; playlist and local clean-up still to do
UPLOADED = 'uploaded'
FAILED = 'failed'            # will not be retried until it is queued again

PENDING = (QUEUED, UPLOADING, FINISHING)


class YouTubeUpload(BaseModel):
    """The upload of one video file. Its ID is the video file's ID."""

    table_name = 'youtube_upload'
    table_command = f"""
        CREATE TABLE IF NOT EXISTS {table_name} (
            id VARCHAR(36) NOT NULL UNIQUE,
            status VARCHAR(16) NOT NULL DEFAULT '{QUEUED}',
            youtube_id VARCHAR(32) DEFAULT NULL,
            account VARCHAR(64) DEFAULT NULL,
            session_url VARCHAR(2048) DEFAULT NULL,
            error VARCHAR(1024) DEFAULT NULL,
            queued_at DATETIME NOT NULL,
            uploaded_at DATETIME DEFAULT NULL,
            PRIMARY KEY (id),
            FOREIGN KEY (id) REFERENCES {VideoFile.table_name}(id)
        );
        """

    def __init__(
            self,
            id: str,
            status: str = QUEUED,
            youtube_id: Optional[str] = None,
            account: Optional[str] = None,
            session_url: Optional[str] = None,
            error: Optional[str] = None,
            queued_at: Optional[datetime] = None,
            uploaded_at: Optional[datetime] = None,
    ) -> None:
        super().__init__()
        self.id = id
        self.status = status
        self.youtube_id = youtube_id
        self.account = account                  # the YouTube channel it went to
        self.session_url = session_url
        self.error = error[:1024] if error else None
        self.queued_at = queued_at or datetime.now(timezone.utc)
        self.uploaded_at = uploaded_at

    @classmethod
    async def pending(cls) -> List[Self]:
        """Uploads still to be done or finished, oldest first."""
        db = await get_db()
        connection = await db.connect()
        cursor = await connection.cursor()
        await cursor.execute(
            f"""
            SELECT * FROM {cls.table_name}
            WHERE status IN ({', '.join([db.char] * len(PENDING))})
            ORDER BY queued_at ASC;
            """,
            PENDING
        )
        rows = await cursor.fetchall()
        columns = cursor.description
        await cursor.close()
        closer = connection.close()
        if closer: await closer
        return [cls.from_row(columns, row) for row in rows]
