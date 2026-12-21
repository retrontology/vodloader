# Vodloader (app)

Python application that captures Twitch streams and can upload them to YouTube. Runs as the main service behind the Docker stack; see the [repository root README](../README.md) for deployment.

## Requirements

- Python 3.8+
- [Playwright](https://playwright.dev/python/) browsers (for chat rendering): `playwright install` after installing dependencies

## Local development

From the `app/` directory:

```bash
python -m venv .venv
source .venv/bin/activate   # or `.venv\Scripts\activate` on Windows
pip install -e .
playwright install
```

Create a `.env` (or copy from repo root `example.env`) and set at least:

- `TWITCH_CLIENT_ID`, `TWITCH_CLIENT_SECRET` – Twitch app credentials
- `WEBHOOK_HOST` – public hostname for Twitch webhooks (e.g. your domain)
- `API_KEY` – secret used to authenticate API requests

Run the app:

```bash
python -m vodloader.run
```

Optional: `-d` / `--debug` for debug logging.

## Configuration (environment)

| Variable | Description | Default |
|----------|-------------|---------|
| `DOWNLOAD_DIR` | Directory for captured VODs | `videos` |
| `TWITCH_CLIENT_ID` | Twitch application client ID | — |
| `TWITCH_CLIENT_SECRET` | Twitch application client secret | — |
| `WEBHOOK_HOST` | Public host for Twitch webhook callbacks | — |
| `WEBHOOK_PORT` | Port Twitch webhooks are served on (e.g. behind proxy) | `8000` |
| `API_HOST` | Bind address for the API server | `0.0.0.0` |
| `API_PORT` | API server port (internal; nginx proxies to this) | `8001` |
| `API_KEY` | API authentication secret | — |
| `DB_TYPE` | Database type: `sqlite` or `mysql` | `sqlite` |
| `DB_PATH` | SQLite database file path | `test.sqlite` |
| `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASS`, `DB_SCHEMA` | MySQL connection (when `DB_TYPE=mysql`) | — |
| `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET` | Google OAuth client for YouTube upload. Uploads are off unless these and the redirect URI are set | — |
| `YOUTUBE_REDIRECT_URI` | Where Google sends the browser after sign-in: this app's `/youtube/auth/callback`, as registered on the OAuth client | — |
| `YOUTUBE_DEFAULT_PRIVACY` | Privacy of uploads for channels that have not set their own: `private`, `unlisted` or `public` | `private` |
| `YOUTUBE_DEFAULT_PLAYLIST_NAME` | Playlist uploads are added to, for channels that have not named their own. `{channel}` is the Twitch channel's name; empty means no playlist | `{channel} VODs` |

## Project layout

```
app/
├── vodloader/
│   ├── run.py           # Entry point: API, webhooks, chat bot, transcoding
│   ├── config.py        # Environment/config loading
│   ├── database.py      # DB access layer
│   ├── migrations.py    # Numbered schema migrations, applied at startup
│   ├── twitch.py        # Twitch API and webhook handling
│   ├── vodloader.py     # Stream subscription and download
│   ├── chat.py          # Twitch chat bot; stores each message with its emotes
│   ├── emotes/          # BTTV/FFZ/7TV emote lists, emote position tags, emote images
│   ├── api/             # Quart REST API (channels, chat config, YouTube)
│   ├── models/          # Data models (channels, videos, etc.)
│   ├── post/            # Post-processing: transcoding, chat overlay
│   │   ├── transcoding.py
│   │   ├── chat/        # Chat overlay: one-time message layout (Playwright), frame building
│   │   └── ...
│   ├── youtube/         # YouTube upload: sign-in, resumable upload, playlists, the upload queue
│   └── ffmpeg/          # FFmpeg helpers
├── tests/               # pytest suite (`pip install -e .[dev]`, then `pytest`)
├── pyproject.toml
├── __about__.py         # Version
└── README.md            # This file
```

- **API** (`vodloader.api`): Quart app; channel management, chat overlay config and YouTube upload. Served by Hypercorn on `API_HOST:API_PORT`; in Docker, nginx proxies external traffic to it.
- **Twitch**: App auth, webhook server for stream online/offline, and IRC-style chat bot for live chat.
- **Post**: After a stream is captured, videos are queued for transcoding and optional chat overlay rendering.
- **YouTube** (`vodloader.youtube`): A video whose channel has uploads switched on is queued when its post-processing finishes. The queue is the `youtube_upload` table, so it survives restarts, and it is worked through oldest first.

## API

The REST API is served on `API_HOST:API_PORT` (in Docker, nginx proxies port 8000 to it). All endpoints require authentication via the `secret` header set to your `API_KEY` value.

Responses are JSON with a `status` field: `"success"`, `"error"`, or `"info"`. Errors include a `message`; success responses may include `message`, `channels`, `config`, or `updated_fields`.

### Channels

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/channels` | List all channels with config (`login`, `name`, `active`, `quality`, `delete_original_video`). |
| `POST` | `/channel/<name>` | Add or activate a channel. Body (optional): `quality`, `delete_original_video`. |
| `PUT` | `/channel/<name>` | Update channel config. Body: any of `quality`, `delete_original_video`. |
| `DELETE` | `/channel/<name>` | Deactivate a channel. |

`<name>` is the Twitch channel login (case-insensitive). Valid `quality`: `best`, `worst`, `source`, `1080p`, `720p`, `480p`, `360p`, `160p`. `delete_original_video` is a boolean.

### Chat overlay config

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/channels/<channel_name>/config/chat` | Get chat overlay config for the channel. |
| `PUT` | `/channels/<channel_name>/config/chat` | Update chat overlay config. Body: any of the fields below. |
| `POST` | `/channels/<channel_name>/config/chat/reset` | Reset chat overlay config to defaults. |

**PUT body fields** (all optional): `font_family` (string, max 100 chars), `font_size` (int, 8–72), `font_style` (`normal`, `italic`, `oblique`), `font_weight` (`normal`, `bold`, or `100`–`900`), `text_color`, `text_shadow_color` (hex e.g. `#ffffff`), `text_shadow_size` (int, 0–10), `overlay_width`, `overlay_height` (int, 100–3840), `position` (`top-left`, `top-right`, `bottom-left`, `bottom-right`, `left`, `right`), `padding` (int, 0–200), `message_duration` (number, 5–300 seconds), `keep_chat_overlay` (boolean).

### YouTube upload

Setting it up:

1. In the Google Cloud console, enable the **YouTube Data API v3** and create an OAuth client of type *Web application*. Add this app's `/youtube/auth/callback` URL to its authorized redirect URIs.
2. Set `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET` and `YOUTUBE_REDIRECT_URI`, and restart.
3. `GET /youtube/auth/url`, open the returned link in a browser, and sign in as the owner of the YouTube channel. Repeat for each YouTube channel.
4. `PUT /channels/<channel_name>/config/youtube` with `{"enable_youtube_upload": true}`. With more than one YouTube channel signed in, also set `account`.

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/youtube/auth/url` | Get a Google sign-in link, valid for 10 minutes. |
| `GET` | `/youtube/auth/callback` | Where Google sends the browser afterwards. Not called by hand; takes no API key. |
| `GET` | `/youtube/accounts` | List signed-in YouTube channels and whether any needs to sign in again. |
| `GET` | `/channels/<channel_name>/config/youtube` | Get the channel's upload settings, and the values an upload would use. |
| `PUT` | `/channels/<channel_name>/config/youtube` | Update upload settings. Body: any of the fields below. |
| `GET` | `/youtube/uploads` | List uploads with their status, YouTube link and last error. |
| `POST` | `/youtube/uploads/<video_id>` | Queue a processed video by hand, or queue a failed upload again. |

| Field | Meaning | Default |
|-------|---------|---------|
| `enable_youtube_upload` | Upload this channel's videos once they are processed | `false` |
| `account` | ID of the YouTube channel to upload to | the only signed-in one |
| `title_template` | Video title. Placeholders: `{title}`, `{category}`, `{date}`, `{channel}`, `{part}` | `{title}` |
| `description_template` | Video description, same placeholders | stream date, category and Twitch link |
| `privacy` | `private`, `unlisted` or `public` | `YOUTUBE_DEFAULT_PRIVACY` |
| `playlist_name` | Playlist every upload is added to; created if it does not exist. `""` for none | `YOUTUBE_DEFAULT_PLAYLIST_NAME` |
| `delete_after_upload` | Delete the local video files once the upload has finished | `false` |

Send `null` for a field to go back to its default.

- The chat-overlay version of a video is uploaded when the channel makes one, otherwise the plain transcode.
- A stream recorded in several parts becomes one video per part, with ` - part N` added to the title unless the template uses `{part}`. A stream title too long for YouTube's 100 characters is shortened.
- Only videos processed while uploads are on are queued automatically. Older ones can be queued with `POST /youtube/uploads/<video_id>`.
- Uploads are resumable: after a restart or a network failure an upload continues where it stopped.
- When the API project's daily quota runs out, the queue pauses until it resets at midnight Pacific time.
- If Google stops accepting a channel's sign-in, its uploads wait and `/youtube/accounts` shows `needs_sign_in`; signing in again resumes them.
- Google keeps uploads from an API project that has not passed its [compliance audit](https://support.google.com/youtube/contact/yt_api_form) private, whatever `privacy` says.
- The sign-in's refresh token is stored in the database (`youtube_account`), not encrypted.

## Running

- **Production (Docker):** The image runs `python -m vodloader.run`. Use the root `compose.yml` and `.env` at repo root.
- **Local:** Same command after `pip install -e .` and configuring `.env` in `app/` (or env vars). Ensure `WEBHOOK_HOST` is reachable by Twitch.
