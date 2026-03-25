"""
voice_generator.py

Primary: Groq TTS (Orpheus/troy) — API based, no RAM requirements, works on Pi
Fallback: pyttsx3

TPD handling:
  Free tier = 3600 tokens/day
  If daily limit hit, calculates seconds until midnight UTC and waits
  This means a run started in the evening may pause overnight and resume
  Set GROQ_TTS_UPGRADE=true in .env if you have Dev tier (no TPD limit)
"""

import os, re, time, math, subprocess, platform
from datetime import datetime, timezone
from groq import Groq
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "config", ".env"))

try:
    from modules.paths import AUDIO_DIR
except ImportError:
    AUDIO_DIR = os.path.join(os.path.dirname(__file__), "..", "assets", "audio")
os.makedirs(AUDIO_DIR, exist_ok=True)

GROQ_API_KEY     = os.getenv("GROQ_API_KEY", "")
GROQ_TTS_MODEL   = "canopylabs/orpheus-v1-english"
GROQ_TTS_VOICE   = os.getenv("GROQ_TTS_VOICE", "troy")
GROQ_TTS_UPGRADE = os.getenv("GROQ_TTS_UPGRADE", "false").lower() == "true"

# Free tier limits
TPM_LIMIT        = 1200   # tokens per minute
TPD_LIMIT        = 3600   # tokens per day (free tier)
TTS_CHUNK_SIZE   = 400    # smaller chunks = fewer tokens per call, more scenes per day
TPM_WAIT         = 65     # seconds between chunks on free tier


# ── TPD reset wait ────────────────────────────────────────────────────────────

def _seconds_until_midnight_utc():
    """Calculate seconds until midnight UTC when TPD resets."""
    now   = datetime.now(timezone.utc)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    from datetime import timedelta
    midnight += timedelta(days=1)
    secs = (midnight - now).total_seconds()
    return max(secs, 60)

def _wait_for_tpd_reset():
    secs    = _seconds_until_midnight_utc()
    hours   = int(secs // 3600)
    minutes = int((secs % 3600) // 60)
    print(f"\n[Voice] ⏳ Daily token limit hit. Waiting {hours}h {minutes}m for midnight UTC reset...")
    print(f"[Voice]    Will resume at {datetime.now(timezone.utc).strftime('%H:%M UTC')} + {hours}h {minutes}m")

    # Sleep in chunks so we can show progress
    chunk = 300  # 5 min chunks
    elapsed = 0
    while elapsed < secs:
        sleep_for = min(chunk, secs - elapsed)
        time.sleep(sleep_for)
        elapsed += sleep_for
        remaining = secs - elapsed
        if remaining > 60:
            h = int(remaining // 3600)
            m = int((remaining % 3600) // 60)
            print(f"[Voice]    {h}h {m}m remaining...")

    print("[Voice] ✅ TPD reset — resuming TTS generation")


# ── Text splitting ────────────────────────────────────────────────────────────

def _split_text(text, max_chars=TTS_CHUNK_SIZE):
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    chunks, current = [], ""
    for s in sentences:
        if len(current) + len(s) + 1 <= max_chars:
            current = (current + " " + s).strip()
        else:
            if current: chunks.append(current)
            current = s
    if current: chunks.append(current)
    return chunks if chunks else [text]


# ── Groq TTS ──────────────────────────────────────────────────────────────────

def _generate_groq_tts(text, output_path, retries=3):
    """
    Generate audio via Groq TTS.
    Handles TPM (per minute) and TPD (per day) rate limits intelligently.
    """
    client     = Groq(api_key=GROQ_API_KEY)
    chunks     = _split_text(text)
    chunk_data = []

    for i, chunk in enumerate(chunks):
        if i > 0 and not GROQ_TTS_UPGRADE:
            # Free tier: wait between chunks to respect TPM
            print(f"    [TTS] Waiting {TPM_WAIT}s (TPM)...", end=" ", flush=True)
            time.sleep(TPM_WAIT)
            print("ok")

        for attempt in range(retries):
            try:
                response = client.audio.speech.create(
                    model=GROQ_TTS_MODEL,
                    voice=GROQ_TTS_VOICE,
                    input=chunk,
                    response_format="wav"
                )
                chunk_data.append(response.read())
                break
            except Exception as e:
                err = str(e)
                if "tokens per day" in err.lower() or "TPD" in err:
                    # Daily limit — wait for reset
                    _wait_for_tpd_reset()
                    # retry after reset
                    continue
                elif "tokens per minute" in err.lower() or "TPM" in err:
                    wait = 65
                    m = re.search(r"try again in ([0-9.]+)s", err.lower())
                    if m: wait = float(m.group(1)) + 2
                    print(f"    [TTS] TPM limit, waiting {int(wait)}s...", end=" ", flush=True)
                    time.sleep(wait)
                    print("ok")
                    continue
                else:
                    raise

    if not chunk_data:
        raise RuntimeError("No audio generated")

    # Merge chunks
    if len(chunk_data) == 1:
        with open(output_path, "wb") as f: f.write(chunk_data[0])
    else:
        # Use soundfile for merging to avoid wave module integer overflow
        try:
            import soundfile as sf
            import numpy as np
            import io as _io
            arrays = []
            sr = 24000
            for data in chunk_data:
                arr, sr = sf.read(_io.BytesIO(data))
                arrays.append(arr)
            combined = np.concatenate(arrays)
            sf.write(output_path, combined, sr)
        except ImportError:
            # Fallback to wave module
            import wave, io
            combined_frames, params = b"", None
            for data in chunk_data:
                with wave.open(io.BytesIO(data)) as wf:
                    if params is None: params = wf.getparams()
                    combined_frames += wf.readframes(wf.getnframes())
            with wave.open(output_path, "wb") as out:
                out.setparams(params)
                out.writeframes(combined_frames)

    return output_path


# ── pyttsx3 fallback ──────────────────────────────────────────────────────────

def _generate_pyttsx3(text, output_path):
    import pyttsx3
    _com = False
    if platform.system() == "Windows":
        try:
            import pythoncom
            pythoncom.CoInitialize()
            _com = True
        except ImportError:
            pass
    try:
        engine = pyttsx3.init()
        voices = engine.getProperty("voices")
        for v in voices:
            if any(k in v.name.lower() for k in ["george","david","mark","male","james"]):
                engine.setProperty("voice", v.id); break
        engine.setProperty("rate", 160)
        engine.setProperty("volume", 1.0)
        engine.save_to_file(text, output_path)
        engine.runAndWait()
    finally:
        if _com:
            import pythoncom
            pythoncom.CoUninitialize()
    return output_path


# ── Public API ────────────────────────────────────────────────────────────────

def generate_scene_audio(narration_text, scene_index, run_id, manhwa_title=None, chapter=None):
    """Generate audio for a single scene. Returns path to WAV or None."""
    # Use descriptive filename if manhwa/chapter provided
    if manhwa_title and chapter:
        safe = manhwa_title.lower().replace(" ", "_").replace("'", "").replace(".", "")
        output_path = os.path.join(AUDIO_DIR, f"{safe}_ch{int(chapter):03d}_{run_id}_scene_{scene_index:02d}.wav")
    else:
        output_path = os.path.join(AUDIO_DIR, f"{run_id}_scene_{scene_index:02d}.wav")

    if os.path.exists(output_path) and os.path.getsize(output_path) > 1000:
        print(f"[Voice] Scene {scene_index+1} already exists — skipping")
        return output_path

    if GROQ_API_KEY:
        try:
            tier = "Dev" if GROQ_TTS_UPGRADE else "Free"
            print(f"[Voice] Scene {scene_index+1}: Groq TTS ({GROQ_TTS_VOICE}, {tier})...", end=" ", flush=True)
            _generate_groq_tts(narration_text, output_path)
            kb = os.path.getsize(output_path) // 1024
            print(f"✅ {kb}KB")
            return output_path
        except Exception as e:
            print(f"⚠️  Groq TTS failed: {e} — trying pyttsx3")

    try:
        print(f"[Voice] Scene {scene_index+1}: pyttsx3 fallback...")
        _generate_pyttsx3(narration_text, output_path)
        print(f"[Voice] ✅ Scene {scene_index+1} (pyttsx3)")
        return output_path
    except Exception as e:
        print(f"[Voice] ❌ All TTS failed for scene {scene_index+1}: {e}")
        return None


def generate_all_scene_audio(scenes, run_id, manhwa_title=None, chapter=None):
    """Generate audio for all scenes sequentially."""
    total = len(scenes)
    tier  = "Dev tier" if GROQ_TTS_UPGRADE else "Free tier (may wait for resets)"
    print(f"[Voice] Generating {total} audio files via Groq TTS ({GROQ_TTS_VOICE}) — {tier}")

    results = []
    for i, scene in enumerate(scenes):
        print(f"[Voice] Processing {i+1}/{total}...")
        path = generate_scene_audio(scene["narration"], i, run_id, manhwa_title, chapter)
        results.append(path)
    return results


def get_audio_duration(audio_path):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", audio_path],
        capture_output=True, text=True
    )
    try:
        return float(result.stdout.strip())
    except Exception:
        return 5.0
