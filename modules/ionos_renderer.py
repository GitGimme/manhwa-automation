"""
ionos_renderer.py — IONOS VPS render client

SSHes into the IONOS VPS, uploads render.py + assets zip, runs render.py
remotely, downloads the resulting MP4 back to the Pi, then cleans up /tmp/.

Called by video_builder.py when USE_IONOS=true (primary renderer).
Falls back gracefully; caller tries next renderer on any exception.

Returns (video_path, []) on success, (None, []) on failure.
The empty list is a segments placeholder for interface compatibility.
"""

import os
import re
import json
import time
import zipfile
import tempfile

from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "config", ".env"))

IONOS_HOST     = os.getenv("IONOS_HOST", "")
IONOS_USER     = os.getenv("IONOS_USER", "root")
IONOS_SSH_KEY  = os.path.expanduser(os.getenv("IONOS_SSH_KEY", "~/.ssh/id_rsa"))
IONOS_PASSWORD = os.getenv("IONOS_PASSWORD", "")

try:
    from modules.paths import OUTPUT_DIR
except ImportError:
    OUTPUT_DIR = os.path.join(os.path.dirname(__file__), "..", "assets", "output")
os.makedirs(OUTPUT_DIR, exist_ok=True)


# ── SSH connection ─────────────────────────────────────────────────────────────

def _connect():
    """
    Open a paramiko SSH connection to the IONOS VPS.
    Tries key auth first, then falls back to password auth.
    Returns SSHClient (caller must close it).
    """
    import paramiko

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

    connect_kwargs = dict(
        hostname=IONOS_HOST,
        username=IONOS_USER,
        timeout=30,
    )

    # Try key auth first
    if os.path.exists(IONOS_SSH_KEY):
        try:
            client.connect(**connect_kwargs, key_filename=IONOS_SSH_KEY)
            return client
        except Exception:
            pass

    # Fall back to password auth
    if IONOS_PASSWORD:
        client.connect(**connect_kwargs, password=IONOS_PASSWORD)
        return client

    raise RuntimeError(
        "IONOS: no valid SSH key or password — set IONOS_SSH_KEY or IONOS_PASSWORD"
    )


def _run(client, cmd, timeout=600):
    """
    Run a shell command over SSH.
    Always prints stdout+stderr on non-zero exit so failures are visible.
    Raises RuntimeError if the exit status is non-zero.
    Returns (stdout, stderr) strings.
    """
    _, stdout, stderr = client.exec_command(cmd, timeout=timeout)
    exit_status = stdout.channel.recv_exit_status()
    out = stdout.read().decode(errors="replace").strip()
    err = stderr.read().decode(errors="replace").strip()
    if exit_status != 0:
        if out:
            print(f"[IONOS] stdout: {out[-800:]}")
        if err:
            print(f"[IONOS] stderr: {err[-800:]}")
        raise RuntimeError(f"Remote command failed (exit {exit_status})")
    return out, err


# ── Asset packaging ────────────────────────────────────────────────────────────

def _package_assets(scenes, image_paths, audio_paths, music_path,
                    run_id, manhwa, chapter_number):
    """Bundle all render assets into a zip. Returns local zip path."""
    manhwa_safe = re.sub(r"[^a-zA-Z0-9_]", "_", manhwa["title"])
    ch          = int(chapter_number)
    zip_path    = os.path.join(tempfile.gettempdir(), f"{run_id}_ionos.zip")

    print(f"[IONOS] Packaging assets...", end=" ", flush=True)
    narrations = {}

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for i, img in enumerate(image_paths):
            if img and os.path.exists(img):
                ext = os.path.splitext(img)[1]
                zf.write(img, f"panels/{manhwa_safe}/ch{ch:03d}/panel_{i+1:03d}{ext}")

        for i, aud in enumerate(audio_paths):
            if aud and os.path.exists(aud):
                zf.write(aud, f"audio/{os.path.basename(aud)}")

        if music_path and os.path.exists(music_path):
            zf.write(music_path, f"music/{os.path.basename(music_path)}")

        for i, scene in enumerate(scenes):
            if isinstance(scene, dict) and scene.get("narration"):
                narrations[str(i)] = scene["narration"]
        if narrations:
            zf.writestr("narrations.json", json.dumps(narrations))

    mb = os.path.getsize(zip_path) / (1024 * 1024)
    print(f"{mb:.1f} MB")
    return zip_path


# ── SCP upload / download ──────────────────────────────────────────────────────

def _scp_put(client, local_path, remote_path):
    """Upload a local file to the VPS via SFTP."""
    sftp = client.open_sftp()
    try:
        sftp.put(local_path, remote_path)
    finally:
        sftp.close()


def _scp_get(client, remote_path, local_path):
    """Download a file from the VPS via SFTP."""
    sftp = client.open_sftp()
    try:
        sftp.get(remote_path, local_path)
    finally:
        sftp.close()


# ── Public entry point ─────────────────────────────────────────────────────────

def render_with_ionos(scenes, image_paths, audio_paths, music_path,
                      run_id, manhwa, chapter_number, **kwargs):
    """
    Full IONOS VPS render pipeline.

    1. Package assets into a zip
    2. SSH into VPS; upload render.py + zip to /tmp/
    3. Unzip assets on VPS; run render.py
    4. Download resulting MP4 back to Pi
    5. Clean up /tmp/ on VPS

    Returns (video_path, []) on success, (None, []) on failure.
    """
    if not IONOS_HOST:
        print("[IONOS] IONOS_HOST not set in config/.env — skipping")
        return None, []

    print(f"\n[IONOS] Starting render — {manhwa['title']} Ch.{chapter_number}")
    print(f"[IONOS] Host: {IONOS_HOST}")

    render_script = os.path.join(
        os.path.dirname(__file__), "..", ".github", "scripts", "render.py"
    )
    if not os.path.exists(render_script):
        print(f"[IONOS] render.py not found at {render_script}")
        return None, []

    # 1. Package assets locally
    zip_path = _package_assets(
        scenes, image_paths, audio_paths,
        music_path, run_id, manhwa, chapter_number,
    )

    remote_zip    = f"/tmp/{run_id}_assets.zip"
    remote_render = f"/tmp/{run_id}_render.py"
    remote_work   = f"/tmp/{run_id}_work"
    local_output  = os.path.join(OUTPUT_DIR, f"{run_id}_final.mp4")

    client = None
    try:
        # 2. Connect
        print(f"[IONOS] Connecting...", end=" ", flush=True)
        client = _connect()
        print("OK")

        # 3. Upload render.py
        print(f"[IONOS] Uploading render.py...", end=" ", flush=True)
        _scp_put(client, render_script, remote_render)
        print("OK")

        # 4. Upload assets zip
        zip_mb = os.path.getsize(zip_path) / (1024 * 1024)
        print(f"[IONOS] Uploading assets ({zip_mb:.1f} MB)...", end=" ", flush=True)
        _scp_put(client, zip_path, remote_zip)
        print("OK")

        # Clean up local zip
        try:
            os.unlink(zip_path)
        except Exception:
            pass

        # 5. Unzip on VPS into render_assets/ (where render.py expects them)
        print(f"[IONOS] Extracting assets on VPS...")
        _run(client,
             f"mkdir -p {remote_work}/render_assets && "
             f"unzip -q {remote_zip} -d {remote_work}/render_assets")

        # Ensure ffmpeg is available
        _run(client, "which ffmpeg || apt-get install -y ffmpeg -qq", timeout=120)

        # Ensure Pillow is available
        _run(client, "pip3 install moviepy pillow --break-system-packages -q", timeout=180)

        # 6. Debug: show what landed on the VPS
        print(f"[IONOS] Checking VPS directory structure...")
        ls_out, _ = _run(
            client,
            f"ls -la {remote_work}/render_assets/ && "
            f"ls -la {remote_work}/render_assets/panels/ 2>/dev/null || echo 'no panels dir'",
        )
        print(f"[IONOS] {ls_out}")

        # 7. Run render.py on VPS
        # render.py only takes --run_id, --manhwa, --chapter; reads from
        # render_assets/ and writes output to output/{run_id}_final.mp4
        print(f"[IONOS] Running render.py on VPS...")
        ch  = int(chapter_number)
        cmd = (
            f"cd {remote_work} && "
            f"python3 {remote_render} "
            f"--run_id {run_id} "
            f"--manhwa '{manhwa['title']}' "
            f"--chapter {ch}"
        )
        _run(client, cmd, timeout=7200)

        # render.py writes to output/{run_id}_final.mp4 inside the work dir
        remote_output = f"{remote_work}/output/{run_id}_final.mp4"

        # 8. Verify output exists
        out, _ = _run(client, f"test -f {remote_output} && stat -c '%s' {remote_output}")
        size_bytes = int(out.strip()) if out.strip().isdigit() else 0
        if size_bytes < 1024 * 1024:
            raise RuntimeError(
                f"Remote output too small ({size_bytes} bytes) — render likely failed"
            )
        print(f"[IONOS] Remote output: {size_bytes/(1024*1024):.1f} MB")

        # 8. Download result
        print(f"[IONOS] Downloading output...", end=" ", flush=True)
        _scp_get(client, remote_output, local_output)
        local_mb = os.path.getsize(local_output) / (1024 * 1024)
        print(f"OK ({local_mb:.1f} MB)")

        # 9. Clean up VPS
        print(f"[IONOS] Cleaning up VPS /tmp/...", end=" ", flush=True)
        _run(client,
             f"rm -rf {remote_work} {remote_zip} {remote_render}",
             timeout=30)
        print("OK")

        print(f"[IONOS] Render complete: {os.path.basename(local_output)}")
        return local_output, []

    except Exception as e:
        print(f"\n[IONOS] Error: {e}")
        # Attempt cleanup even on failure
        if client:
            try:
                client.exec_command(
                    f"rm -rf {remote_work} {remote_zip} {remote_render}"
                )
            except Exception:
                pass
        # Remove partial local output
        if os.path.exists(local_output):
            try:
                os.unlink(local_output)
            except Exception:
                pass
        return None, []

    finally:
        if client:
            client.close()
        # Always clean local zip if it still exists
        if os.path.exists(zip_path):
            try:
                os.unlink(zip_path)
            except Exception:
                pass
