# Slim base: the full python image adds ~1 GB of compilers and dev headers
# that nothing here needs at runtime (every dependency ships a wheel).
FROM python:3.12-slim-bookworm

ENV DOWNLOAD_DIR=/opt/vodloader/videos \
    DB_PATH=/opt/vodloader/database/db.sqlite \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# ffmpeg for recording/transcoding; libgl1 + libglib2.0-0 are what
# opencv-contrib-python loads at import (the full base image had them).
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/vodloader

# Install dependencies against a stub package first, so these large layers
# (Python packages, Chromium) are reused when only the source changes. The
# install is editable, so the real source copied below is what runs.
COPY __about__.py pyproject.toml README.md /opt/vodloader/
RUN mkdir -p vodloader && touch vodloader/__init__.py \
    && python -m pip install -e .

# Playwright browser and system deps for chat overlay generation (Chromium only)
RUN playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*

COPY vodloader/ /opt/vodloader/vodloader/

VOLUME /opt/vodloader/videos
VOLUME /opt/vodloader/database

EXPOSE 8000 8001

CMD ["python", "-m", "vodloader.run"]
