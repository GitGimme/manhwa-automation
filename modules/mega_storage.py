"""Verified, non-destructive uploads of localization outputs to MEGA via rclone."""
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}


class MegaStorageError(RuntimeError):
    """Raised when MEGA upload or verification fails."""


def safe_remote_component(value):
    component = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value).strip())
    if component in {"", ".", ".."}:
        raise MegaStorageError("Invalid empty or unsafe MEGA path component.")
    return component


def _run_rclone(args, timeout=900):
    executable = shutil.which("rclone")
    if not executable:
        raise MegaStorageError("rclone is not installed or is not on PATH.")
    command = [executable, *[str(item) for item in args]]
    try:
        result = subprocess.run(command, check=False, capture_output=True,
                                text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise MegaStorageError("rclone timed out.") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "Unknown rclone error").strip()
        raise MegaStorageError("rclone failed (" + str(result.returncode) + "): " + detail[-1200:])
    return result


def _upload_and_verify(local_path, remote_path):
    local_path = Path(local_path)
    if not local_path.is_file():
        raise MegaStorageError("Upload source is missing: " + str(local_path))
    _run_rclone(["copyto", str(local_path), remote_path, "--transfers", "1", "--retries", "2"])
    _run_rclone(["check", str(local_path), remote_path, "--one-way", "--download"])
    return {"local_path": str(local_path), "remote_path": remote_path,
            "size_bytes": local_path.stat().st_size, "verified": True}


def upload_localization_outputs(source_paths, artifact_dir, cleaned_dir, localized_dir,
                                manhwa_title, chapter_number,
                                remote_root="mega:ManhwaAutomation"):
    """Upload originals, cleaned panels, localized panels and JSON manifests.

    Layout: source/<series>/chNNN, panels/<series>/chNNN/{cleaned,localized,manifests}.
    Uploads are verified individually. No local or remote deletion is performed.
    """
    if not remote_root or ":" not in remote_root:
        raise MegaStorageError("remote_root must be an rclone remote path, e.g. mega:ManhwaAutomation")
    series = safe_remote_component(manhwa_title)
    chapter = "ch" + str(int(chapter_number)).zfill(3)
    root = remote_root.rstrip("/")
    source_dir = root + "/source/" + series + "/" + chapter
    panel_dir = root + "/panels/" + series + "/" + chapter
    source_paths = [Path(path) for path in source_paths]
    if not source_paths:
        raise MegaStorageError("No original panel files were supplied.")
    if len({p.name.lower() for p in source_paths}) != len(source_paths):
        raise MegaStorageError("Original panel filenames must be unique within the chapter.")

    artifact_dir, cleaned_dir, localized_dir = map(Path, (artifact_dir, cleaned_dir, localized_dir))
    files = []
    for path in source_paths:
        if path.suffix.lower() not in IMAGE_SUFFIXES:
            raise MegaStorageError("Unsupported original panel format: " + str(path))
        files.append((path, source_dir + "/" + path.name))
    for directory, folder in ((cleaned_dir, "cleaned"), (localized_dir, "localized")):
        if not directory.is_dir():
            raise MegaStorageError("Expected output directory is missing: " + str(directory))
        images = sorted(p for p in directory.iterdir()
                        if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES)
        if not images:
            raise MegaStorageError("No panel images found in " + str(directory))
        files.extend((path, panel_dir + "/" + folder + "/" + path.name) for path in images)

    for name in ("source_text.json", "chapter_context.json", "translations.json",
                 "visual_adaptation_report.json"):
        path = artifact_dir / name
        if path.is_file():
            files.append((path, panel_dir + "/manifests/" + name))
    if not any(remote.endswith("/manifests/visual_adaptation_report.json") for _, remote in files):
        raise MegaStorageError("Visual adaptation report is missing; refusing incomplete upload.")

    uploaded = [_upload_and_verify(local, remote) for local, remote in files]
    report = {"schema_version": 1, "remote_root": root, "manhwa": manhwa_title,
              "chapter": int(chapter_number), "file_count": len(uploaded),
              "verified_file_count": len(uploaded), "files": uploaded,
              "local_files_retained": True}
    report_path = artifact_dir / "mega_upload_manifest.json"
    artifact_dir.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix="mega_upload_manifest.", suffix=".tmp",
                                     dir=str(artifact_dir))
    try:
        with __import__("os").fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        __import__("os").replace(temporary, report_path)
    except Exception:
        try:
            __import__("os").unlink(temporary)
        except OSError:
            pass
        raise
    verified_manifest = _upload_and_verify(
        report_path, panel_dir + "/manifests/mega_upload_manifest.json")
    report["file_count"] += 1
    report["verified_file_count"] += 1
    report["files"].append(verified_manifest)
    return report
