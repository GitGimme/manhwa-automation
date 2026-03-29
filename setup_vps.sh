#!/bin/bash
# setup_vps.sh — Install all dependencies on the IONOS VPS
#
# Run once after cloning the repo:
#   bash /root/manhwa-automation/setup_vps.sh
#
# Uses Aliyun mirror because PyPI (pypi.org) is DNS-blocked on this VPS.

set -e

MIRROR="https://mirrors.aliyun.com/pypi/simple/"
TRUST="--trusted-host mirrors.aliyun.com"
VENV311="/root/manhwa-automation/venv311"
VENV="/root/manhwa-automation/venv"

echo "=== IONOS VPS dependency setup ==="
echo "Mirror: $MIRROR"
echo ""

# ── Create venv311 if it doesn't exist ────────────────────────────────────────
if [ ! -f "$VENV311/bin/python3.11" ]; then
    echo "Creating venv311 (Python 3.11)..."
    python3.11 -m venv "$VENV311"
fi

# ── Create venv if it doesn't exist ───────────────────────────────────────────
if [ ! -f "$VENV/bin/python3" ]; then
    echo "Creating venv (Python 3.12)..."
    python3 -m venv "$VENV"
fi

# ── Helper ─────────────────────────────────────────────────────────────────────
pip_install() {
    local pip_bin="$1"
    shift
    "$pip_bin" install -i "$MIRROR" $TRUST "$@"
}

# ── venv311 (Python 3.11) — main pipeline + manga-image-translator ────────────
echo ""
echo "--- Installing into venv311 (Python 3.11) ---"

pip_install "$VENV311/bin/pip" --upgrade pip

pip_install "$VENV311/bin/pip" \
    anthropic \
    groq \
    openai \
    httpx \
    requests \
    python-dotenv \
    Pillow \
    numpy \
    opencv-python \
    scikit-image \
    moviepy \
    ffmpeg-python \
    yt-dlp \
    paramiko \
    google-api-python-client \
    google-auth-httplib2 \
    google-auth-oauthlib \
    shotstack-sdk \
    openpyxl \
    tqdm \
    python-dateutil \
    pytz

# manga-image-translator and its heavy deps (torch etc.)
echo ""
echo "--- Installing manga-image-translator into venv311 ---"
pip_install "$VENV311/bin/pip" \
    torch \
    torchvision \
    colorama \
    langcodes \
    regex \
    aiohttp

pip_install "$VENV311/bin/pip" \
    "git+https://github.com/zyddnys/manga-image-translator.git" \
    || echo "WARNING: manga-image-translator git install failed — try manually"

# ── venv (Python 3.12) — main pipeline (no MIT needed here) ──────────────────
echo ""
echo "--- Installing into venv (Python 3.12) ---"

pip_install "$VENV/bin/pip" --upgrade pip

pip_install "$VENV/bin/pip" \
    anthropic \
    groq \
    openai \
    httpx \
    requests \
    python-dotenv \
    Pillow \
    numpy \
    opencv-python \
    moviepy \
    ffmpeg-python \
    yt-dlp \
    paramiko \
    google-api-python-client \
    google-auth-httplib2 \
    google-auth-oauthlib \
    shotstack-sdk \
    openpyxl \
    tqdm \
    python-dateutil \
    pytz

echo ""
echo "=== Setup complete ==="
echo "venv311 : $VENV311"
echo "venv    : $VENV"
