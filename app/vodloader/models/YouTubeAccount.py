from vodloader.models import BaseModel


class YouTubeAccount(BaseModel):
    """A YouTube channel the app has been allowed to upload to."""

    table_name = 'youtube_account'
    table_command = f"""
        CREATE TABLE IF NOT EXISTS {table_name} (
            id VARCHAR(64) NOT NULL UNIQUE,
            title VARCHAR(255) NOT NULL,
            refresh_token VARCHAR(2048) NOT NULL,
            needs_sign_in BOOL NOT NULL DEFAULT 0,
            PRIMARY KEY (id)
        );
        """

    def __init__(
            self,
            id: str,
            title: str,
            refresh_token: str,
            needs_sign_in: bool = False,
    ) -> None:
        super().__init__()
        self.id = id                            # the YouTube channel ID
        self.title = title
        self.refresh_token = refresh_token
        # Set when Google rejects the refresh token; cleared by signing in again.
        self.needs_sign_in = needs_sign_in
