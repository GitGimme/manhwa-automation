"""
test_audio_identify.py
Transcribes audio files using Groq Whisper to identify chapter content.

Usage:
    python test_audio_identify.py
    python test_audio_identify.py --all
    python test_audio_identify.py --file assets/audio/21a09ffe_scene_00.wav
"""

import os
import sys
import argparse
import subprocess
import tempfile

# ── Load API key directly ─────────────────────────────────────────────────────
GROQ_API_KEY = ""
env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config", ".env")
if os.path.exists(env_path):
    with open(env_path) as f:
        for line in f:
            line = line.strip()
            if line.startswith("GROQ_API_KEY="):
                GROQ_API_KEY = line.split("=", 1)[1].strip()
                break

# ── Audio directory ───────────────────────────────────────────────────────────
AUDIO_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "audio")


def get_duration(path):
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, timeout=10
        )
        return float(r.stdout.strip())
    except Exception:
        return 0.0


def transcribe(wav_path, secs=20):
    """Transcribe first N seconds using Groq Whisper API."""
    if not GROQ_API_KEY:
        print("  ERROR: GROQ_API_KEY not found in config/.env")
        return None

    # Convert first N seconds to small mp3
    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
        tmp_path = tmp.name

    try:
        r = subprocess.run([
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", wav_path, "-t", str(secs),
            "-q:a", "5", tmp_path
        ], capture_output=True)

        if r.returncode != 0:
            print(f"  ffmpeg failed: {r.stderr.decode()[:100]}")
            return None

        import groq
        client = groq.Groq(api_key=GROQ_API_KEY)
        with open(tmp_path, "rb") as f:
            result = client.audio.transcriptions.create(
                model="whisper-large-v3-turbo",
                file=f,
                response_format="text"
            )
        return result.strip() if result else None

    except Exception as e:
        print(f"  Transcription error: {e}")
        return None
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir",  default=AUDIO_DIR)
    parser.add_argument("--file", default=None)
    parser.add_argument("--secs", default=20, type=int)
    parser.add_argument("--all",  action="store_true")
    args = parser.parse_args()

    print(f"[Audio Identifier]")
    print(f"API Key: {'found' if GROQ_API_KEY else 'MISSING'}")
    print(f"Audio dir: {args.dir}")

    if not GROQ_API_KEY:
        print("ERROR: Add GROQ_API_KEY to config/.env")
        sys.exit(1)

    # Single file mode
    if args.file:
        path = args.file
        if not os.path.exists(path):
            print(f"File not found: {path}")
            sys.exit(1)
        dur = get_duration(path)
        size_mb = os.path.getsize(path) / (1024*1024)
        print(f"\nFile: {os.path.basename(path)}")
        print(f"Size: {size_mb:.1f}MB | Duration: {dur:.1f}s")
        print(f"Transcribing first {args.secs}s...")
        text = transcribe(path, args.secs)
        if text:
            print(f"\nContent:\n{text}")
        return

    # Directory scan
    if not os.path.isdir(args.dir):
        print(f"Directory not found: {args.dir}")
        sys.exit(1)

    # Find valid wav files (>10KB)
    files = sorted([
        os.path.join(args.dir, f)
        for f in os.listdir(args.dir)
        if f.endswith(".wav") and os.path.getsize(os.path.join(args.dir, f)) > 10000
    ])

    if not files:
        print("No valid audio files found")
        return

    print(f"Found {len(files)} valid audio files\n")

    # Group by run_id
    groups = {}
    for f in files:
        name = os.path.basename(f)
        run_id = name.split("_scene_")[0] if "_scene_" in name else "unknown"
        if run_id not in groups:
            groups[run_id] = []
        groups[run_id].append(f)

    for run_id, run_files in sorted(groups.items()):
        total_dur = sum(get_duration(f) for f in run_files)
        print(f"{'='*60}")
        print(f"Run ID:   {run_id}")
        print(f"Scenes:   {len(run_files)}")
        print(f"Duration: {total_dur/60:.1f} minutes total")
        print(f"{'='*60}")

        if args.all:
            for i, f in enumerate(sorted(run_files)):
                dur = get_duration(f)
                size_kb = os.path.getsize(f) // 1024
                print(f"\n  Scene {i+1}/{len(run_files)}: {os.path.basename(f)}")
                print(f"  {dur:.1f}s | {size_kb}KB")
                print(f"  Transcribing...", end=" ", flush=True)
                text = transcribe(f, args.secs)
                if text:
                    print(f"\n  {text[:200]}")
                else:
                    print("failed")
        else:
            # Just transcribe first scene
            first = sorted(run_files)[0]
            print(f"\nTranscribing first scene: {os.path.basename(first)}")
            text = transcribe(first, args.secs)
            if text:
                print(f"\nContent:\n{text}")
            print(f"\nAll scenes:")
            for f in sorted(run_files):
                dur = get_duration(f)
                size_kb = os.path.getsize(f) // 1024
                print(f"  {os.path.basename(f):45s} {dur:6.1f}s  {size_kb}KB")

        print()

    print("Done. To transcribe every scene run:")
    print("  python test_audio_identify.py --all")


if __name__ == "__main__":
    main()
