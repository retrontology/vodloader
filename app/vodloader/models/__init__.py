from .base import *
from .TwitchChannel import TwitchChannel
from .TwitchChannelUpdate import TwitchChannelUpdate
from .TwitchStream import TwitchStream
from .VideoFile import VideoFile
from .YouTubeAccount import YouTubeAccount
from .YouTubePlaylist import YouTubePlaylist
from .YouTubeUpload import YouTubeUpload
from .Message import Message
from .ClearChatEvent import ClearChatEvent
from .ClearMsgEvent import ClearMsgEvent
from .ChannelConfig import ChannelConfig


MODELS: List[BaseModel] = [
    TwitchChannel,
    TwitchStream,
    TwitchChannelUpdate,
    VideoFile,
    YouTubeAccount,
    YouTubePlaylist,
    YouTubeUpload,
    Message,
    ClearChatEvent,
    ClearMsgEvent,
    ChannelConfig,
]


async def initialize_models():
    """Create any missing tables, then bring existing ones up to date."""
    from vodloader.migrations import run_migrations

    for model in MODELS:
        await model.initialize()
    await run_migrations()
