from vodloader.models import BaseModel
from typing import Self, Optional


class ChannelConfig(BaseModel):
    DEFAULT_CHAT_FONT_FAMILY = "Roboto Mono"
    DEFAULT_CHAT_FONT_SIZE = 14
    DEFAULT_CHAT_FONT_STYLE = "normal"
    DEFAULT_CHAT_FONT_WEIGHT = "normal"
    DEFAULT_CHAT_TEXT_COLOR = "#ffffff"
    DEFAULT_CHAT_TEXT_SHADOW_COLOR = "#000000"
    DEFAULT_CHAT_TEXT_SHADOW_SIZE = 1
    DEFAULT_CHAT_POSITION = "top-left"
    DEFAULT_CHAT_PADDING = 20
    DEFAULT_CHAT_MESSAGE_DURATION = 30.0
    DEFAULT_ENABLE_CHAT_OVERLAY = False
    DEFAULT_KEEP_CHAT_OVERLAY = True

    table_name = 'channel_config'
    table_command = f"""
        CREATE TABLE IF NOT EXISTS {table_name} (
            id INT UNSIGNED NOT NULL UNIQUE,
            quality VARCHAR(8) NOT NULL DEFAULT 'best',
            delete_original_video BOOL NOT NULL,
            chat_font_family VARCHAR(100) DEFAULT NULL,
            chat_font_size INT DEFAULT NULL,
            chat_font_style VARCHAR(20) DEFAULT NULL,
            chat_font_weight VARCHAR(20) DEFAULT NULL,
            chat_text_color VARCHAR(7) DEFAULT NULL,
            chat_text_shadow_color VARCHAR(7) DEFAULT NULL,
            chat_text_shadow_size INT DEFAULT NULL,
            chat_overlay_width INT DEFAULT NULL,
            chat_overlay_height INT DEFAULT NULL,
            chat_position VARCHAR(20) DEFAULT NULL,
            chat_padding INT DEFAULT NULL,
            chat_message_duration FLOAT DEFAULT NULL,
            enable_chat_overlay BOOL DEFAULT FALSE,
            keep_chat_overlay BOOL DEFAULT TRUE,
            enable_youtube_upload BOOL DEFAULT FALSE,
            youtube_account VARCHAR(64) DEFAULT NULL,
            youtube_title_template VARCHAR(255) DEFAULT NULL,
            youtube_description_template VARCHAR(5000) DEFAULT NULL,
            youtube_privacy VARCHAR(16) DEFAULT NULL,
            youtube_playlist_name VARCHAR(150) DEFAULT NULL,
            delete_after_upload BOOL DEFAULT FALSE,
            PRIMARY KEY (id),
            FOREIGN KEY (id) REFERENCES twitch_channel(id) ON DELETE CASCADE
        );
        """

    id: int
    quality: str
    delete_original_video: bool
    
    # Chat overlay fields
    chat_font_family: Optional[str]
    chat_font_size: Optional[int]
    chat_font_style: Optional[str]
    chat_font_weight: Optional[str]
    chat_text_color: Optional[str]
    chat_text_shadow_color: Optional[str]
    chat_text_shadow_size: Optional[int]
    chat_overlay_width: Optional[int]
    chat_overlay_height: Optional[int]
    chat_position: Optional[str]
    chat_padding: Optional[int]
    chat_message_duration: Optional[float]
    enable_chat_overlay: Optional[bool]
    keep_chat_overlay: Optional[bool]

    # YouTube upload fields. None means "use the app-wide default".
    enable_youtube_upload: bool
    youtube_account: Optional[str]
    youtube_title_template: Optional[str]
    youtube_description_template: Optional[str]
    youtube_privacy: Optional[str]
    youtube_playlist_name: Optional[str]
    delete_after_upload: bool

    def __init__(
        self,
        id: int,
        quality: str = 'best',
        delete_original_video: bool = False,
        chat_font_family: Optional[str] = None,
        chat_font_size: Optional[int] = None,
        chat_font_style: Optional[str] = None,
        chat_font_weight: Optional[str] = None,
        chat_text_color: Optional[str] = None,
        chat_text_shadow_color: Optional[str] = None,
        chat_text_shadow_size: Optional[int] = None,
        chat_overlay_width: Optional[int] = None,
        chat_overlay_height: Optional[int] = None,
        chat_position: Optional[str] = None,
        chat_padding: Optional[int] = None,
        chat_message_duration: Optional[float] = None,
        enable_chat_overlay: Optional[bool] = None,
        keep_chat_overlay: Optional[bool] = None,
        enable_youtube_upload: Optional[bool] = None,
        youtube_account: Optional[str] = None,
        youtube_title_template: Optional[str] = None,
        youtube_description_template: Optional[str] = None,
        youtube_privacy: Optional[str] = None,
        youtube_playlist_name: Optional[str] = None,
        delete_after_upload: Optional[bool] = None,
    ) -> None:
        super().__init__()
        self.id = id
        self.quality = quality
        self.delete_original_video = delete_original_video
        self.chat_font_family = chat_font_family if chat_font_family is not None else self.DEFAULT_CHAT_FONT_FAMILY
        self.chat_font_size = chat_font_size if chat_font_size is not None else self.DEFAULT_CHAT_FONT_SIZE
        self.chat_font_style = chat_font_style if chat_font_style is not None else self.DEFAULT_CHAT_FONT_STYLE
        self.chat_font_weight = chat_font_weight if chat_font_weight is not None else self.DEFAULT_CHAT_FONT_WEIGHT
        self.chat_text_color = chat_text_color if chat_text_color is not None else self.DEFAULT_CHAT_TEXT_COLOR
        self.chat_text_shadow_color = (
            chat_text_shadow_color if chat_text_shadow_color is not None else self.DEFAULT_CHAT_TEXT_SHADOW_COLOR
        )
        self.chat_text_shadow_size = (
            chat_text_shadow_size if chat_text_shadow_size is not None else self.DEFAULT_CHAT_TEXT_SHADOW_SIZE
        )
        self.chat_overlay_width = chat_overlay_width
        self.chat_overlay_height = chat_overlay_height
        self.chat_position = chat_position if chat_position is not None else self.DEFAULT_CHAT_POSITION
        self.chat_padding = chat_padding if chat_padding is not None else self.DEFAULT_CHAT_PADDING
        self.chat_message_duration = (
            chat_message_duration if chat_message_duration is not None else self.DEFAULT_CHAT_MESSAGE_DURATION
        )
        self.enable_chat_overlay = (
            enable_chat_overlay if enable_chat_overlay is not None else self.DEFAULT_ENABLE_CHAT_OVERLAY
        )
        self.keep_chat_overlay = (
            keep_chat_overlay if keep_chat_overlay is not None else self.DEFAULT_KEEP_CHAT_OVERLAY
        )
        self.enable_youtube_upload = bool(enable_youtube_upload)
        self.youtube_account = youtube_account
        self.youtube_title_template = youtube_title_template
        self.youtube_description_template = youtube_description_template
        self.youtube_privacy = youtube_privacy
        self.youtube_playlist_name = youtube_playlist_name
        self.delete_after_upload = bool(delete_after_upload)

    @classmethod
    async def initialize(cls):
        await super().initialize()

        from vodloader import config
        from vodloader.database import get_db

        db = await get_db()
        connection = await db.connect()
        cursor = await connection.cursor()

        try:
            if config.DB_TYPE.lower() == 'sqlite':
                await cursor.execute(f'PRAGMA table_info({cls.table_name});')
                columns = await cursor.fetchall()
                column_names = {column[1] for column in columns}
            else:
                await cursor.execute(f'SHOW COLUMNS FROM {cls.table_name};')
                columns = await cursor.fetchall()
                column_names = {column[0] for column in columns}

            if 'enable_chat_overlay' not in column_names:
                await cursor.execute(
                    f'ALTER TABLE {cls.table_name} ADD COLUMN enable_chat_overlay BOOL DEFAULT FALSE;'
                )
                await connection.commit()
        finally:
            await cursor.close()
            closer = connection.close()
            if closer:
                await closer

    # Configuration getter methods with default value fallbacks
    def get_chat_font_family(self) -> str:
        """Get chat font family."""
        return self.chat_font_family
    
    def get_chat_font_size(self) -> int:
        """Get chat font size."""
        return self.chat_font_size
    
    def get_chat_font_style(self) -> str:
        """Get chat font style."""
        return self.chat_font_style
    
    def get_chat_font_weight(self) -> str:
        """Get chat font weight."""
        return self.chat_font_weight
    
    def get_chat_text_color(self) -> str:
        """Get chat text color."""
        return self.chat_text_color
    
    def get_chat_text_shadow_color(self) -> str:
        """Get chat text shadow color."""
        return self.chat_text_shadow_color
    
    def get_chat_text_shadow_size(self) -> int:
        """Get chat text shadow size."""
        return self.chat_text_shadow_size
    
    def get_chat_overlay_width(self) -> Optional[int]:
        """Get chat overlay width (None means calculate from stream dimensions)"""
        return self.chat_overlay_width
    
    def get_chat_overlay_height(self) -> Optional[int]:
        """Get chat overlay height (None means calculate from stream dimensions)"""
        return self.chat_overlay_height
    
    def get_chat_position(self) -> str:
        """Get chat position for video compositor."""
        return self.chat_position
    
    def get_chat_padding(self) -> int:
        """Get chat padding for video compositor."""
        return self.chat_padding
    

    
    def get_chat_message_duration(self) -> float:
        """Get chat message duration."""
        return self.chat_message_duration

    def get_enable_chat_overlay(self) -> bool:
        """Get enable chat overlay setting."""
        return self.enable_chat_overlay
    
    def get_keep_chat_overlay(self) -> bool:
        """Get keep chat overlay setting."""
        return self.keep_chat_overlay