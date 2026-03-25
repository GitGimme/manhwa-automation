"""
image_generator.py
Generates manhwa-style scene images.

Priority order:
1. HuggingFace Inference API (FLUX.1-schnell) — primary, free tier
2. Gemini 2.0 Flash (google-genai SDK) — fallback
3. Pollinations.ai (no API key) — fallback
4. Placeholder black image — last resort, pipeline never dies

Requires:
  pip install huggingface_hub google-genai
  HUGGINGFACE_API_KEY=hf_xxx in config/.env
  GEMINI_API_KEY=AIza... in config/.env
"""

import os
import time
import requests
import urllib.parse
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "config", ".env"))

HUGGINGFACE_API_KEY = os.getenv("HUGGINGFACE_API_KEY")
GEMINI_API_KEY      = os.getenv("GEMINI_API_KEY")

ASSETS_DIR = os.path.join(os.path.dirname(__file__), "..", "assets", "images")
os.makedirs(ASSETS_DIR, exist_ok=True)

HF_MODEL       = "black-forest-labs/FLUX.1-schnell"
GEMINI_MODEL   = "gemini-2.0-flash-exp"


# ── SOURCE 1: HuggingFace ────────────────────────────────────────────────────

def _generate_huggingface(prompt, output_path):
    from huggingface_hub import InferenceClient
    client = InferenceClient(token=HUGGINGFACE_API_KEY)
    full_prompt = (
        f"Korean manhwa webtoon illustration, anime art style, detailed line art, "
        f"vibrant colors, dramatic shading, cinematic composition. Scene: {prompt}"
    )
    image = client.text_to_image(full_prompt, model=HF_MODEL)
    image.save(output_path)
    return True


# ── SOURCE 2: Gemini ─────────────────────────────────────────────────────────

def _generate_gemini(prompt, output_path):
    from google import genai
    from google.genai import types
    client = genai.Client(api_key=GEMINI_API_KEY)
    full_prompt = (
        f"Generate a high quality Korean manhwa / anime style illustration. "
        f"Style: detailed line art, vibrant colors, dramatic shading, webtoon aesthetic. "
        f"Scene: {prompt}"
    )
    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=full_prompt,
        config=types.GenerateContentConfig(
            response_modalities=["IMAGE", "TEXT"]
        )
    )
    for part in response.candidates[0].content.parts:
        if part.inline_data is not None:
            with open(output_path, "wb") as f:
                f.write(part.inline_data.data)
            return True
    raise ValueError("No image data returned by Gemini")


# ── SOURCE 3: Pollinations ───────────────────────────────────────────────────

def _generate_pollinations(prompt, output_path, retries=3):
    short_prompt = prompt[:300]
    encoded = urllib.parse.quote(
        f"manhwa style illustration: {short_prompt}, Korean webtoon art, vibrant, dramatic lighting"
    )
    url = f"https://image.pollinations.ai/prompt/{encoded}?width=1024&height=1024&nologo=true&seed={int(time.time())}"
    print(f"[ImageGen] Pollinations URL: {url[:90]}...")

    for attempt in range(retries):
        try:
            response = requests.get(url, timeout=90)
            if response.status_code == 429:
                wait = 15 * (attempt + 1)
                print(f"[ImageGen] Pollinations rate limited. Waiting {wait}s...")
                time.sleep(wait)
                continue
            response.raise_for_status()
            with open(output_path, "wb") as f:
                f.write(response.content)
            return True
        except Exception as e:
            print(f"[ImageGen] Pollinations attempt {attempt+1} failed: {e}")
            if attempt < retries - 1:
                time.sleep(10)
    return False


# ── SOURCE 4: Placeholder ────────────────────────────────────────────────────

def _generate_placeholder(output_path):
    """Last resort: solid dark image so the pipeline never crashes."""
    try:
        from PIL import Image, ImageDraw, ImageFont
        img = Image.new("RGB", (1024, 1024), color=(15, 15, 25))
        draw = ImageDraw.Draw(img)
        draw.text((512, 512), "[ Scene Unavailable ]", fill=(80, 80, 100), anchor="mm")
        img.save(output_path)
    except ImportError:
        # PIL not installed — write a minimal valid PNG using raw bytes
        import struct, zlib
        def png_chunk(name, data):
            c = zlib.crc32(name + data) & 0xffffffff
            return struct.pack(">I", len(data)) + name + data + struct.pack(">I", c)
        w = h = 64
        raw = b"\x00" + b"\x0f\x0f\x19" * w
        compressed = zlib.compress(raw * h)
        ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
        png = b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", ihdr) + png_chunk(b"IDAT", compressed) + png_chunk(b"IEND", b"")
        with open(output_path, "wb") as f:
            f.write(png)
    print(f"[ImageGen] ⚠️  Placeholder saved: {os.path.basename(output_path)}")
    return True


# ── MAIN ENTRY ───────────────────────────────────────────────────────────────

def generate_scene_image(image_prompt, scene_index, run_id):
    """
    Generate a single scene image. Tries each source in order.
    Always returns a path — worst case it's a placeholder.
    """
    output_path = os.path.join(ASSETS_DIR, f"{run_id}_scene_{scene_index:02d}.png")

    # 1. HuggingFace (primary)
    if HUGGINGFACE_API_KEY:
        try:
            print(f"[ImageGen] Scene {scene_index}: HuggingFace ({HF_MODEL})...")
            _generate_huggingface(image_prompt, output_path)
            print(f"[ImageGen] ✅ HuggingFace saved: {os.path.basename(output_path)}")
            return output_path
        except ImportError:
            print("[ImageGen] huggingface_hub not installed. Run: pip install huggingface_hub")
        except Exception as e:
            print(f"[ImageGen] HuggingFace failed: {e}")

    # 2. Gemini
    if GEMINI_API_KEY:
        try:
            print(f"[ImageGen] Scene {scene_index}: Gemini ({GEMINI_MODEL})...")
            _generate_gemini(image_prompt, output_path)
            print(f"[ImageGen] ✅ Gemini saved: {os.path.basename(output_path)}")
            return output_path
        except ImportError:
            print("[ImageGen] google-genai not installed. Run: pip install google-genai")
        except Exception as e:
            print(f"[ImageGen] Gemini failed: {e}")

    # 3. Pollinations
    print(f"[ImageGen] Scene {scene_index}: Pollinations...")
    if _generate_pollinations(image_prompt, output_path):
        print(f"[ImageGen] ✅ Pollinations saved: {os.path.basename(output_path)}")
        return output_path

    # 4. Placeholder — pipeline never dies
    print(f"[ImageGen] Scene {scene_index}: All sources failed — using placeholder.")
    _generate_placeholder(output_path)
    return output_path


def generate_all_scene_images(scenes, run_id):
    """
    Generate images for all scenes.
    Returns list of image paths — always fully populated (placeholder on failure).
    """
    image_paths = []
    total = len(scenes)

    for i, scene in enumerate(scenes):
        print(f"[ImageGen] Scene {i+1}/{total}")
        path = generate_scene_image(scene["image_prompt"], i, run_id)
        image_paths.append(path)
        if i < total - 1:
            time.sleep(2)  # Small delay between requests

    successful = sum(1 for p in image_paths if p)
    print(f"[ImageGen] Done: {successful}/{total} images generated.")
    return image_paths

