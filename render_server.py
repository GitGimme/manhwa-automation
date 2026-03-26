"""
render_server.py — Railway render server

Receives a zip of manhwa assets from the Pi, runs render.py in a
background thread, and lets the caller poll for status then download
the finished MP4.

Routes:
  GET  /health              → {"status": "ok"}
  POST /render              → multipart: zip file + run_id, manhwa, chapter
                               → {"job_id": "..."}
  GET  /status/<job_id>     → {"status": queued|running|done|failed,
                                "progress": "...", "error": null}
  GET  /download/<job_id>   → streams MP4 when status == "done"
"""

import os
import sys
import glob
import uuid
import zipfile
import tempfile
import threading
import subprocess

from flask import Flask, request, jsonify, send_file

app  = Flask(__name__)
jobs = {}   # job_id -> dict

RENDER_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "render.py")


# ── Background render thread ──────────────────────────────────────────────────

def _run_render_job(job_id, work_dir, run_id, manhwa, chapter):
    """Run render.py as a subprocess; update jobs[job_id] in place."""
    try:
        jobs[job_id]["status"] = "running"

        cmd = [
            sys.executable, RENDER_SCRIPT,
            "--run_id",  run_id,
            "--manhwa",  manhwa,
            "--chapter", chapter,
        ]

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            cwd=work_dir,
        )

        for line in proc.stdout:
            line = line.rstrip()
            if line:
                print(f"[{job_id[:8]}] {line}", flush=True)
                jobs[job_id]["progress"] = line
                jobs[job_id]["log"].append(line)

        proc.wait()

        if proc.returncode == 0:
            # Find the final MP4 (prefer *_final.mp4, fall back to any mp4)
            all_mp4 = glob.glob(os.path.join(work_dir, "output", "*.mp4"))
            final   = next(
                (f for f in all_mp4 if "final" in os.path.basename(f)),
                all_mp4[0] if all_mp4 else None,
            )
            if final:
                jobs[job_id]["status"]      = "done"
                jobs[job_id]["output_path"] = final
                mb = os.path.getsize(final) / (1024 * 1024)
                print(f"[{job_id[:8]}] Done — {os.path.basename(final)} ({mb:.1f} MB)")
            else:
                jobs[job_id]["status"] = "failed"
                jobs[job_id]["error"]  = "render.py exited 0 but no MP4 found in output/"
        else:
            jobs[job_id]["status"] = "failed"
            jobs[job_id]["error"]  = f"render.py exited with code {proc.returncode}"

    except Exception as e:
        jobs[job_id]["status"] = "failed"
        jobs[job_id]["error"]  = str(e)
        print(f"[{job_id[:8]}] Exception: {e}", flush=True)


# ── Routes ────────────────────────────────────────────────────────────────────

@app.route("/health")
def health():
    return jsonify({"status": "ok"})


@app.route("/render", methods=["POST"])
def render():
    if "zip" not in request.files:
        return jsonify({"error": "Missing 'zip' field in multipart body"}), 400

    run_id  = request.form.get("run_id",  str(uuid.uuid4())[:8])
    manhwa  = request.form.get("manhwa",  "Unknown")
    chapter = request.form.get("chapter", "1")

    zip_file = request.files["zip"]

    # Save and extract zip into a fresh temp dir
    work_dir = tempfile.mkdtemp(prefix=f"render_{run_id}_")
    zip_path = os.path.join(work_dir, "assets.zip")
    zip_file.save(zip_path)

    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(os.path.join(work_dir, "render_assets"))
        os.unlink(zip_path)
    except Exception as e:
        return jsonify({"error": f"Failed to extract zip: {e}"}), 400

    os.makedirs(os.path.join(work_dir, "output"), exist_ok=True)

    job_id = str(uuid.uuid4())
    jobs[job_id] = {
        "status":      "queued",
        "progress":    "",
        "error":       None,
        "output_path": None,
        "work_dir":    work_dir,
        "run_id":      run_id,
        "log":         [],
    }
    print(f"[{job_id[:8]}] Queued: manhwa={manhwa!r} chapter={chapter} run_id={run_id}")

    t = threading.Thread(
        target=_run_render_job,
        args=(job_id, work_dir, run_id, manhwa, chapter),
        daemon=True,
    )
    t.start()

    return jsonify({"job_id": job_id, "status": "queued"})


@app.route("/status/<job_id>")
def status(job_id):
    job = jobs.get(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404
    return jsonify({
        "status":   job["status"],
        "progress": job["progress"],
        "error":    job["error"],
    })


@app.route("/logs/<job_id>")
def logs(job_id):
    job = jobs.get(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404
    return jsonify({"log": job.get("log", [])})


@app.route("/download/<job_id>")
def download(job_id):
    job = jobs.get(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404
    if job["status"] != "done":
        return jsonify({"error": f"Job not done yet (status: {job['status']})"}), 409
    output_path = job.get("output_path")
    if not output_path or not os.path.exists(output_path):
        return jsonify({"error": "Output file missing on server"}), 404
    return send_file(
        output_path,
        mimetype="video/mp4",
        as_attachment=True,
        download_name=os.path.basename(output_path),
    )


# ── Entry ─────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    port = int(os.environ["PORT"])  # no fallback — Railway always sets this
    print(f"[RenderServer] Listening on 0.0.0.0:{port}")
    app.run(host="0.0.0.0", port=port, threaded=True)
