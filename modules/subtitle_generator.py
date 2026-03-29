"""
subtitle_generator.py
Generates SRT subtitle files from audio using Groq Whisper.

- Max 4 words per subtitle line
- Each line gets its own timestamp
- Cached per audio file (regenerates only if audio changes)
- Files saved as {run_id}_scene_{N:02d}.srt
"""

import os
import hashlib
import subprocess
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "config", ".env"))

GROQ_API_KEY    = os.getenv("GROQ_API_KEY", "")
WORDS_PER_LINE  = 4


def _audio_hash(path):
    try:
        st = os.stat(path)
        return hashlib.md5(f"{path}{st.st_size}{st.st_mtime}".encode()).hexdigest()[:8]
    except Exception:
        return "nohash"


def _format_ts(seconds):
    """HH:MM:SS,mmm"""
    seconds = max(0.0, float(seconds))
    h  = int(seconds // 3600)
    m  = int((seconds % 3600) // 60)
    s  = int(seconds % 60)
    ms = int(round((seconds % 1) * 1000))
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _words_to_srt(words, max_per_line=4):
    """Convert word-timestamp list to SRT string."""
    blocks     = []
    current    = []
    line_start = 0.0
    idx        = 1

    def flush():
        nonlocal idx
        if not current:
            return
        text     = " ".join(w for w, _ in current)
        line_end = current[-1][1]
        blocks.append(
            f"{idx}\n{_format_ts(line_start)} --> {_format_ts(line_end)}\n{text}\n"
        )
        idx += 1

    for w in words:
        word  = w.get("word", "").strip()
        start = float(w.get("start", 0))
        end   = float(w.get("end", start + 0.5))
        if not word:
            continue
        if not current:
            line_start = start
        current.append((word, end))
        if len(current) >= max_per_line:
            flush()
            current = []

    flush()
    return "\n".join(blocks)


def _fake_words(text, audio_path):
    """Uniform word timestamps when Whisper doesn't provide word-level data."""
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", audio_path],
            capture_output=True, text=True, timeout=10,
        )
        duration = float(r.stdout.strip())
    except Exception:
        duration = 5.0

    wlist = text.split()
    if not wlist:
        return []
    dt = duration / len(wlist)
    return [{"word": w, "start": i * dt, "end": (i + 1) * dt}
            for i, w in enumerate(wlist)]


def generate_srt(audio_path, srt_path):
    """
    Generate SRT for one audio file using Groq Whisper.
    Returns srt_path on success, None on failure.
    Cache: skips if SRT + hash file exist and audio unchanged.
    """
    if not os.path.exists(audio_path):
        return None

    hash_file    = srt_path + ".hash"
    current_hash = _audio_hash(audio_path)
    if os.path.exists(srt_path) and os.path.exists(hash_file):
        try:
            with open(hash_file) as f:
                if f.read().strip() == current_hash:
                    return srt_path
        except Exception:
            pass

    if not GROQ_API_KEY:
        return None

    try:
        from groq import Groq
        client = Groq(api_key=GROQ_API_KEY)
        with open(audio_path, "rb") as f:
            transcription = client.audio.transcriptions.create(
                file=f,
                model="whisper-large-v3-turbo",
                response_format="verbose_json",
                timestamp_granularities=["word"],
            )
    except Exception as e:
        print(f"  [Subtitle] Whisper error: {e}")
        return None

    words = getattr(transcription, "words", None) or []
    if not words:
        text = getattr(transcription, "text", "").strip()
        if not text:
            return None
        words = _fake_words(text, audio_path)

    srt_dir = os.path.dirname(srt_path)
    if srt_dir:
        os.makedirs(srt_dir, exist_ok=True)

    with open(srt_path, "w", encoding="utf-8") as f:
        f.write(_words_to_srt(words, WORDS_PER_LINE))

    with open(hash_file, "w") as f:
        f.write(current_hash)

    return srt_path


def generate_subtitles_for_chapter(audio_paths, run_id, output_dir):
    """
    Generate SRT files for all scene audio in a chapter.
    Returns list of (audio_path, srt_path_or_None) pairs.
    Cached per audio file.
    """
    os.makedirs(output_dir, exist_ok=True)
    results = []

    for i, audio_path in enumerate(audio_paths):
        srt_path = os.path.join(output_dir, f"{run_id}_scene_{i:02d}.srt")
        print(f"  [Subtitle] Scene {i+1}/{len(audio_paths)}...", end=" ", flush=True)
        result = generate_srt(audio_path, srt_path)
        print("OK" if result else "FAILED")
        results.append((audio_path, result))

    return results
