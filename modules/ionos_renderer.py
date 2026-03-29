"""
ionos_renderer.py — IONOS VPS render client (vault-mount edition)

The IONOS VPS has the Pi's vault mounted at /mnt/vault via SSHFS over
Tailscale, so panels, audio, and music are already accessible on the VPS.

Pipeline:
  1. Upload only render.py (~10 KB) to /tmp/ on VPS
  2. SSH: cd /mnt/vault/youtube_project && python3 /tmp/{run_id}_render.py
         --run_id ... --manhwa ... --chapter ... --vault /mnt/vault
  3. render.py reads from the vault and writes the MP4 back into the vault
  4. Verify the output file exists locally (shared vault — no download needed)
  5. Clean up /tmp/{run_id}_render.py on VPS

Returns (video_path, []) on success, (None, []) on failure.
The empty list is a segments placeholder for interface compatibility.
"""

import os
import re
import subprocess

from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "config", ".env"))

try:
    from modules.paths import DEVICE, VAULT_ROOT, PYTHON_CMD
except ImportError:
    from paths import DEVICE, VAULT_ROOT, PYTHON_CMD

IONOS_HOST      = os.getenv("IONOS_HOST", "")
IONOS_USER      = os.getenv("IONOS_USER", "root")
IONOS_SSH_KEY   = os.path.expanduser(os.getenv("IONOS_SSH_KEY", "~/.ssh/id_rsa"))
IONOS_PASSWORD  = os.getenv("IONOS_PASSWORD", "")
IONOS_VAULT_PATH = os.getenv("IONOS_VAULT_PATH", "/mnt/vault")

try:
    from modules.paths import OUTPUT_DIR, safe_name, chapter_output_dir
except ImportError:
    OUTPUT_DIR = os.path.join(os.path.dirname(__file__), "..", "assets", "output")
    def safe_name(title):
        return re.sub(r"[^a-zA-Z0-9_]", "_", title)
    def chapter_output_dir(title, chapter):
        return os.path.join(OUTPUT_DIR, safe_name(title), f"ch{int(chapter):03d}")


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
            client.get_transport().set_keepalive(60)
            return client
        except Exception:
            pass

    # Fall back to password auth
    if IONOS_PASSWORD:
        client.connect(**connect_kwargs, password=IONOS_PASSWORD)
        client.get_transport().set_keepalive(60)
        return client

    raise RuntimeError(
        "IONOS: no valid SSH key or password — set IONOS_SSH_KEY or IONOS_PASSWORD"
    )


def _run(client, cmd, timeout=600):
    """
    Run a shell command over SSH.
    timeout controls how long to wait for the command to finish (seconds).
    Pass timeout=None to wait indefinitely (used for long renders).
    Always prints stdout+stderr on non-zero exit so failures are visible.
    Raises RuntimeError if the exit status is non-zero.
    Returns (stdout, stderr) strings.
    """
    # Do not pass timeout to exec_command — it applies to individual socket
    # reads, not total runtime, and can cause premature -1 exit codes on
    # long-running commands. We enforce the wall-clock timeout ourselves.
    _, stdout, stderr = client.exec_command(cmd)
    if timeout is not None:
        stdout.channel.settimeout(timeout)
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


def _scp_put(client, local_path, remote_path):
    """Upload a local file to the VPS via SFTP."""
    sftp = client.open_sftp()
    try:
        sftp.put(local_path, remote_path)
    finally:
        sftp.close()


# ── Public entry point ─────────────────────────────────────────────────────────

def _render_local(scenes, image_paths, audio_paths, music_path,
                  run_id, manhwa, chapter_number):
    """
    Run render.py directly on the IONOS VPS (no SSH needed — we are already here).
    Uses PYTHON_CMD from paths.py (python3.11 in venv311).
    """
    render_script = os.path.join(
        os.path.dirname(__file__), "..", ".github", "scripts", "render.py"
    )
    if not os.path.exists(render_script):
        print(f"[IONOS-local] render.py not found at {render_script}")
        return None, []

    ch         = int(chapter_number)
    out_dir    = chapter_output_dir(manhwa["title"], chapter_number)
    local_out  = os.path.join(out_dir, f"{run_id}_final.mp4")

    cmd = [
        PYTHON_CMD, "-u", render_script,
        "--run_id", run_id,
        "--manhwa", manhwa["title"],
        "--chapter", str(ch),
        "--vault", VAULT_ROOT,
    ]
    print(f"[IONOS-local] Running render.py locally with {PYTHON_CMD}")
    try:
        result = subprocess.run(cmd, timeout=1800)
        if result.returncode != 0:
            print(f"[IONOS-local] render.py exited {result.returncode}")
            return None, []
    except subprocess.TimeoutExpired:
        print("[IONOS-local] render.py timed out")
        return None, []
    except Exception as e:
        print(f"[IONOS-local] Error: {e}")
        return None, []

    if not os.path.exists(local_out):
        print(f"[IONOS-local] Output not found: {local_out}")
        return None, []

    mb = os.path.getsize(local_out) / (1024 * 1024)
    print(f"[IONOS-local] Done: {os.path.basename(local_out)} ({mb:.1f} MB)")
    return local_out, []


def render_with_ionos(scenes, image_paths, audio_paths, music_path,
                      run_id, manhwa, chapter_number, **kwargs):
    """
    Vault-mount render pipeline.
    On IONOS: runs render.py locally (no SSH needed).
    On Pi:    SSHes to IONOS, uploads render.py, runs it via vault mount.

    Returns (video_path, []) on success, (None, []) on failure.
    """
    # When already on IONOS, skip SSH entirely
    if DEVICE == "ionos":
        return _render_local(scenes, image_paths, audio_paths, music_path,
                             run_id, manhwa, chapter_number)

    if not IONOS_HOST:
        print("[IONOS] IONOS_HOST not set in config/.env — skipping")
        return None, []

    print(f"\n[IONOS] Starting render — {manhwa['title']} Ch.{chapter_number}")
    print(f"[IONOS] Host: {IONOS_HOST}  Vault: {IONOS_VAULT_PATH}")

    render_script = os.path.join(
        os.path.dirname(__file__), "..", ".github", "scripts", "render.py"
    )
    if not os.path.exists(render_script):
        print(f"[IONOS] render.py not found at {render_script}")
        return None, []

    ch            = int(chapter_number)
    remote_render = f"/tmp/{run_id}_render.py"
    out_dir       = chapter_output_dir(manhwa["title"], chapter_number)
    local_output  = os.path.join(out_dir, f"{run_id}_final.mp4")

    client = None
    try:
        # 1. Connect
        print(f"[IONOS] Connecting...", end=" ", flush=True)
        client = _connect()
        print("OK")

        # 2. Ensure dependencies on VPS (use Aliyun mirror — PyPI is blocked on IONOS)
        _run(client, "which ffmpeg || apt-get install -y ffmpeg -qq", timeout=120)
        _run(client,
             "pip3 install moviepy pillow"
             " -i https://mirrors.aliyun.com/pypi/simple/"
             " --trusted-host mirrors.aliyun.com"
             " --break-system-packages -q",
             timeout=180)

        # 3. Upload render.py
        print(f"[IONOS] Uploading render.py...", end=" ", flush=True)
        _scp_put(client, render_script, remote_render)
        print("OK")

        # 4. Debug: confirm vault is mounted and assets are present
        print(f"[IONOS] Checking vault mount on VPS...")
        ls_out, _ = _run(
            client,
            f"ls {IONOS_VAULT_PATH}/youtube_project/assets/panels/ 2>/dev/null "
            f"|| echo 'vault not mounted or panels missing'",
        )
        print(f"[IONOS] vault/assets/panels: {ls_out[:200]}")

        # 5. Run render.py on VPS — stream stdout line by line in real time
        print(f"[IONOS] Running render.py on VPS...")
        cmd = (
            f"cd {IONOS_VAULT_PATH}/youtube_project && "
            f"python3 -u {remote_render} "
            f"--run_id {run_id} "
            f"--manhwa '{manhwa['title']}' "
            f"--chapter {ch} "
            f"--vault {IONOS_VAULT_PATH}"
        )
        _, stdout_stream, stderr_stream = client.exec_command(cmd)
        stdout_stream.channel.set_keepalive(60)
        # Stream stdout as lines arrive
        for line in iter(stdout_stream.readline, ""):
            line = line.rstrip("\n")
            if line:
                print(f"  [IONOS] {line}", flush=True)
        render_exit = stdout_stream.channel.recv_exit_status()
        render_err  = stderr_stream.read().decode(errors="replace").strip()
        if render_exit != 0:
            if render_err:
                print(f"[IONOS] stderr: {render_err[-800:]}")
            raise RuntimeError(f"render.py failed (exit {render_exit})")

        # 6. Clean up /tmp/ on VPS
        print(f"[IONOS] Cleaning up VPS /tmp/...", end=" ", flush=True)
        _run(client, f"rm -f {remote_render}", timeout=30)
        print("OK")

        # 7. Verify output exists locally (written to shared vault by render.py)
        if not os.path.exists(local_output):
            raise RuntimeError(
                f"Output not found at {local_output} after render"
            )
        mb = os.path.getsize(local_output) / (1024 * 1024)
        print(f"[IONOS] Render complete: {os.path.basename(local_output)} ({mb:.1f} MB)")
        return local_output, []

    except Exception as e:
        print(f"\n[IONOS] Error: {e}")
        # Attempt cleanup even on failure
        if client:
            try:
                client.exec_command(f"rm -f {remote_render}")
            except Exception:
                pass
        return None, []

    finally:
        if client:
            client.close()
