"""
test_kokoro.py

Tests Kokoro TTS on your machine.
Generates sample audio for every available voice so you can
pick the best one for manhwa narration.

Usage:
    python test_kokoro.py                    # test all voices
    python test_kokoro.py --voice bm_george  # test one voice
    python test_kokoro.py --text "your text" # custom text

Output:
    assets/voice_samples/<voice_name>.wav
"""

import os
import sys
import time
import argparse

import sys; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from modules.paths import VOICE_SAMPLES_DIR as SAMPLE_DIR
os.makedirs(SAMPLE_DIR, exist_ok=True)

# ── All available Kokoro voices ───────────────────────────────────────────────
VOICES = {
    # British Male — best for dramatic manhwa narration
    "bm_george": "British Male — deep, authoritative",
    "bm_lewis":  "British Male — smooth, storyteller",
    "bm_daniel": "British Male — clear, neutral",
    "bm_fable":  "British Male — expressive",

    # American Male
    "am_adam":    "American Male — confident",
    "am_michael": "American Male — warm",
    "am_echo":    "American Male — crisp",
    "am_eric":    "American Male — natural",
    "am_fenrir":  "American Male — intense",
    "am_liam":    "American Male — casual",
    "am_onyx":    "American Male — deep",
    "am_santa":   "American Male — jolly",

    # British Female
    "bf_emma":     "British Female — elegant",
    "bf_isabella": "British Female — warm",
    "bf_alice":    "British Female — bright",
    "bf_lily":     "British Female — soft",

    # American Female
    "af_heart":   "American Female — emotional",
    "af_bella":   "American Female — expressive",
    "af_nicole":  "American Female — clear",
    "af_aoede":   "American Female — storyteller",
    "af_jessica": "American Female — natural",
    "af_kore":    "American Female — crisp",
    "af_nova":    "American Female — energetic",
    "af_river":   "American Female — calm",
    "af_sarah":   "American Female — warm",
    "af_sky":     "American Female — light",
}

# ── Test text — manhwa narration sample ───────────────────────────────────────
DEFAULT_TEXT = (
    "Kim Dok-ja had read the same novel every single day for ten years. "
    "On the subway. During lunch breaks. In the dark of his apartment past midnight. "
    "Always the same story. Always alone. "
    "The novel was called Ways of Survival, and tonight — after a decade — it was ending. "
    "He did not know that the ending had already begun."
)


# ── Kokoro generator ──────────────────────────────────────────────────────────

_pipelines = {}

def get_pipeline(lang_code):
    if lang_code not in _pipelines:
        from kokoro import KPipeline
        print(f"  Loading pipeline for lang_code='{lang_code}'...")
        _pipelines[lang_code] = KPipeline(lang_code=lang_code)
    return _pipelines[lang_code]

def generate_voice(voice, text, output_path, speed=1.0):
    import soundfile as sf
    import numpy as np

    lang_code = "b" if voice.startswith("b") else "a"
    pipeline  = get_pipeline(lang_code)

    audio_chunks = []
    try:
        generator = pipeline(text, voice=voice, speed=speed, split_pattern=r'\n+')
        for i, (gs, ps, audio) in enumerate(generator):
            if audio is not None and len(audio) > 0:
                audio_chunks.append(audio)
    except TypeError as e:
        if "NoneType" in str(e):
            raise RuntimeError(
                "espeak-ng not installed. British voices need it.\n"
                "   Download: https://github.com/espeak-ng/espeak-ng/releases\n"
                "   Get: espeak-ng-20191129-b702b03-x64.msi\n"
                "   Or try an American voice: python test_kokoro.py --voice am_adam"
            )
        raise

    if not audio_chunks:
        raise ValueError("Kokoro returned empty audio — try a different voice")

    combined = np.concatenate(audio_chunks)
    sf.write(output_path, combined, 24000)
    duration = len(combined) / 24000
    return duration


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Test Kokoro TTS voices")
    parser.add_argument("--voice",  default=None, help="Test a single voice (e.g. bm_george)")
    parser.add_argument("--text",   default=DEFAULT_TEXT, help="Text to synthesize")
    parser.add_argument("--speed",  default=1.0, type=float, help="Speech speed (0.5-2.0)")
    parser.add_argument("--list",   action="store_true", help="List all available voices")
    args = parser.parse_args()

    # Just list voices
    if args.list:
        print("\nAvailable Kokoro voices:\n")
        for v, desc in VOICES.items():
            print(f"  {v:<16} — {desc}")
        print()
        return

    # Check Kokoro is installed
    try:
        import kokoro
        import soundfile
        import numpy
    except ImportError as e:
        print(f"❌ Missing dependency: {e}")
        print("   Run: pip install kokoro soundfile torch torchvision torchaudio")
        sys.exit(1)

    # Single voice test
    if args.voice:
        if args.voice not in VOICES:
            print(f"❌ Unknown voice: {args.voice}")
            print(f"   Run with --list to see all voices")
            sys.exit(1)
        voices_to_test = {args.voice: VOICES[args.voice]}
    else:
        voices_to_test = VOICES

    print(f"\n{'='*60}")
    print(f"  KOKORO TTS VOICE TESTER")
    print(f"  Testing {len(voices_to_test)} voice(s) | Speed: {args.speed}x")
    print(f"  Output: {SAMPLE_DIR}/")
    print(f"{'='*60}\n")
    print(f"Text sample:\n\"{args.text[:80]}...\"\n")

    results = []
    failed  = []

    for i, (voice, desc) in enumerate(voices_to_test.items()):
        out_path = os.path.join(SAMPLE_DIR, f"{voice}.wav")

        # Skip if already generated
        if os.path.exists(out_path) and os.path.getsize(out_path) > 1000:
            print(f"  [{i+1}/{len(voices_to_test)}] {voice:<16} ⚡ cached")
            results.append((voice, desc, out_path))
            continue

        print(f"  [{i+1}/{len(voices_to_test)}] {voice:<16} {desc}...", end=" ", flush=True)
        t0 = time.time()

        try:
            duration = generate_voice(voice, args.text, out_path, speed=args.speed)
            elapsed  = time.time() - t0
            kb       = os.path.getsize(out_path) // 1024
            rtf      = elapsed / duration  # real-time factor (lower = faster)
            print(f"✅ {duration:.1f}s audio | {kb}KB | {elapsed:.1f}s render (RTF {rtf:.2f}x)")
            results.append((voice, desc, out_path))
        except Exception as e:
            print(f"❌ {e}")
            failed.append(voice)

    # Summary
    print(f"\n{'='*60}")
    print(f"  RESULTS: {len(results)} succeeded, {len(failed)} failed")
    print(f"{'='*60}")
    print(f"\nFiles saved to: {os.path.abspath(SAMPLE_DIR)}\n")

    if results:
        print("Recommended voices for manhwa narration:")
        for v in ["bm_george", "bm_lewis", "am_onyx", "am_fenrir", "am_adam"]:
            if any(r[0] == v for r in results):
                p = os.path.join(SAMPLE_DIR, f"{v}.wav")
                if os.path.exists(p):
                    print(f"  ★ {v:<16} — {VOICES.get(v,'')}")

    if failed:
        print(f"\nFailed voices: {', '.join(failed)}")

    # Save reference file
    ref_path = os.path.join(SAMPLE_DIR, "VOICES_REFERENCE.txt")
    with open(ref_path, "w", encoding="utf-8") as f:
        f.write("KOKORO VOICE REFERENCE\n" + "="*40 + "\n\n")
        for voice, desc in VOICES.items():
            status = "OK" if voice not in failed else "FAIL"
            f.write(f"{status} {voice:<16} — {desc}\n")
        f.write(f"\nGenerated: {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write(f"Speed: {args.speed}x\n")
    print(f"\nReference saved: {ref_path}")

    # Set the best voice in voice_generator config hint
    print(f"\nTo set your preferred voice, edit modules/voice_generator.py:")
    print(f"  KOKORO_VOICE = \"bm_george\"  # change to your preferred voice")


if __name__ == "__main__":
    main()
