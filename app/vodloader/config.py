import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

DOWNLOAD_DIR = Path(os.environ.get("DOWNLOAD_DIR", "videos"))
TWITCH_CLIENT_ID = os.environ.get("TWITCH_CLIENT_ID")
TWITCH_CLIENT_SECRET = os.environ.get("TWITCH_CLIENT_SECRET")
WEBHOOK_HOST = os.environ.get("WEBHOOK_HOST")
WEBHOOK_PORT = os.environ.get("WEBHOOK_PORT", "8000")
API_HOST = os.environ.get("API_HOST", "0.0.0.0")
API_PORT = os.environ.get("API_PORT", "8001")
API_KEY = os.environ.get("API_KEY")
DB_TYPE = os.environ.get("DB_TYPE", "sqlite")
DB_PATH = os.environ.get("DB_PATH", "test.sqlite")
DB_HOST = os.environ.get("DB_HOST")
DB_PORT = os.environ.get("DB_PORT")
DB_USER = os.environ.get("DB_USER")
DB_PASS = os.environ.get("DB_PASS")
DB_SCHEMA = os.environ.get("DB_SCHEMA", "vodloader")
# Downloaded emote images are kept here so each is fetched once.
EMOTE_CACHE_DIR = Path(os.environ.get("EMOTE_CACHE_DIR", DOWNLOAD_DIR / ".emote_cache"))

# YouTube upload. The client ID and secret come from an OAuth client in the
# Google Cloud console; the redirect URI must be registered on that client and
# lead to this app's /youtube/auth/callback route.
YOUTUBE_CLIENT_ID = os.environ.get("YOUTUBE_CLIENT_ID")
YOUTUBE_CLIENT_SECRET = os.environ.get("YOUTUBE_CLIENT_SECRET")
YOUTUBE_REDIRECT_URI = os.environ.get("YOUTUBE_REDIRECT_URI")
# Privacy of uploads for channels that have not chosen their own: private,
# unlisted or public. Google keeps uploads private until the API project has
# passed its compliance audit, whatever is asked for here.
YOUTUBE_DEFAULT_PRIVACY = os.environ.get("YOUTUBE_DEFAULT_PRIVACY", "private").lower()
# Playlist every upload is added to, for channels that have not named their
# own. {channel} is the Twitch channel's name. Empty means no playlist.
YOUTUBE_DEFAULT_PLAYLIST_NAME = os.environ.get("YOUTUBE_DEFAULT_PLAYLIST_NAME", "{channel} VODs")



if not DOWNLOAD_DIR.exists():
    DOWNLOAD_DIR.mkdir()
