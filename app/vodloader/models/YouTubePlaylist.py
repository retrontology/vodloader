from vodloader.models import BaseModel


class YouTubePlaylist(BaseModel):
    """A playlist the app found or created, remembered by account and name."""

    table_name = 'youtube_playlist'
    table_command = f"""
        CREATE TABLE IF NOT EXISTS {table_name} (
            id VARCHAR(64) NOT NULL UNIQUE,
            account VARCHAR(64) NOT NULL,
            title VARCHAR(150) NOT NULL,
            PRIMARY KEY (id)
        );
        """

    def __init__(self, id: str, account: str, title: str) -> None:
        super().__init__()
        self.id = id                            # the YouTube playlist ID
        self.account = account
        self.title = title
