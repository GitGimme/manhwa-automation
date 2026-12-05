"""Stream MangaDex chapter pages directly into MEGA without local image files.

The Pi orchestrates requests and rclone; image bytes flow from the HTTP response
straight into `rclone rcat`. Each remote object is MD5-verified before the
chapter manifest is committed. Existing remote originals are never overwritten.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import PurePosixPath

import requests

from modules.mega_storage import MegaStorageError, safe_remote_component

API_BASE = "https://api.mangadex.org"
HEADERS = {"User-Agent": "ManhwaAutomation/1.0", "Accept": "application/json"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
MAX_RETRIES = 3
RETRY_DELAY = 2
CHUNK_SIZE = 256 * 1024


class MangaDexIngestError(RuntimeError):
    """Raised when chapter discovery, streaming, or remote verification fails."""


def _rclone(args, *, input_bytes=None, timeout=900):
    executable = shutil.which("rclone")
    if not executable:
        raise MangaDexIngestError("rclone is not installed or not on PATH.")
    try:
        result = subprocess.run(
            [executable, *[str(item) for item in args]],
            input=input_bytes, capture_output=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise MangaDexIngestError("rclone timed out: " + " ".join(args[:2])) from exc
    if result.returncode:
        detail = (result.stderr or result.stdout or b"Unknown rclone error").decode(
            "utf-8", errors="replace"
        ).strip()
        raise MangaDexIngestError("rclone failed: " + detail[-1000:])
    return result.stdout.decode("utf-8", errors="replace").strip()


def _api_json(url, params=None, *, stream=False):
    last_error = None
    for attempt in range(MAX_RETRIES):
        try:
            response = requests.get(
                url, params=params, headers=HEADERS, timeout=(15, 90),
                stream=stream,
            )
            response.raise_for_status()
            return response if stream else response.json()
        except Exception as exc:
            last_error = exc
            if attempt + 1 < MAX_RETRIES:
                time.sleep(RETRY_DELAY * (attempt + 1))
    raise MangaDexIngestError("MangaDex request failed: " + str(last_error))


def _safe_extension(filename):
    suffix = PurePosixPath(str(filename)).suffix.lower()
    if suffix not in IMAGE_SUFFIXES:
        raise MangaDexIngestError("MangaDex returned an unsupported image type: " + suffix)
    return suffix


def _find_manga(title, manga_id=None):
    if manga_id:
        payload = _api_json(API_BASE + "/manga/" + str(manga_id))
        data = payload.get("data")
        if not data:
            raise MangaDexIngestError("MangaDex manga ID was not found: " + str(manga_id))
        return data
    payload = _api_json(API_BASE + "/manga", {
        "title": title, "limit": 10, "order[relevance]": "desc",
    })
    candidates = payload.get("data") or []
    if not candidates:
        raise MangaDexIngestError("MangaDex series not found: " + title)
    # Search ranking is useful, but avoid silently selecting a weak title match.
    wanted = re.sub(r"[^a-z0-9]", "", title.lower())
    for candidate in candidates:
        titles = candidate.get("attributes", {}).get("title", {})
        aliases = candidate.get("attributes", {}).get("altTitles", [])
        names = list(titles.values()) + [
            value for group in aliases for value in group.values()
        ]
        if any(re.sub(r"[^a-z0-9]", "", str(name).lower()) == wanted for name in names):
            return candidate
    if len(candidates) == 1:
        return candidates[0]
    raise MangaDexIngestError(
        "MangaDex returned multiple possible series; provide the exact MangaDex ID."
    )


def _chapter_formats(chapter_number):
    raw = str(chapter_number).strip()
    if not raw:
        raise MangaDexIngestError("Chapter number is required.")
    formats = [raw]
    try:
        number = float(raw)
        if number.is_integer():
            integer = int(number)
            formats.extend([str(integer), str(float(integer)), "%02d" % integer])
    except ValueError:
        pass
    return list(dict.fromkeys(formats))


def _find_chapter(manga_id, chapter_number, language=None):
    candidates = {}
    for chapter_label in _chapter_formats(chapter_number):
        params = {
            "manga": manga_id, "chapter": chapter_label,
            "limit": 100, "offset": 0, "order[chapter]": "asc",
        }
        if language:
            params["translatedLanguage[]"] = [language]
        while True:
            payload = _api_json(API_BASE + "/chapter", params)
            batch = payload.get("data") or []
            for item in batch:
                candidates[item["id"]] = item
            params["offset"] += len(batch)
            if not batch or params["offset"] >= payload.get("total", 0):
                break
    if not candidates:
        raise MangaDexIngestError(
            "Exact chapter " + str(chapter_number) +
            " was not found. No index-based or fuzzy chapter fallback was used."
        )
    versions = list(candidates.values())
    versions.sort(key=lambda item: (
        item.get("attributes", {}).get("pages", 0),
        item.get("attributes", {}).get("readableAt", ""),
    ), reverse=True)
    return versions[0]


def _remote_md5(remote_path):
    output = _rclone(["md5sum", remote_path], timeout=180)
    match = re.match(r"^([0-9a-fA-F]{32})\\s+", output)
    if not match:
        raise MangaDexIngestError(
            "MEGA did not return a usable MD5 checksum for " + remote_path
        )
    return match.group(1).lower()


def _stream_response_to_mega(response, remote_path, *, already_exists=False):
    """Stream one HTTP response into rclone rcat, hashing without a local file."""
    executable = shutil.which("rclone")
    if not executable:
        raise MangaDexIngestError("rclone is not installed or not on PATH.")
    digest = hashlib.md5()
    size = 0
    process = None
    if not already_exists:
        process = subprocess.Popen(
            [executable, "rcat", remote_path, "--retries", "2"],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
    try:
        for chunk in response.iter_content(chunk_size=CHUNK_SIZE):
            if not chunk:
                continue
            digest.update(chunk)
            size += len(chunk)
            if process is not None:
                process.stdin.write(chunk)
        if size <= 500:
            raise MangaDexIngestError("Downloaded image is unexpectedly small.")
    except Exception:
        if process is not None:
            try:
                process.stdin.close()
                process.kill()
                process.wait(timeout=10)
            except Exception:
                pass
        raise
    finally:
        response.close()

    if process is not None:
        process.stdin.close()
        stderr = process.stderr.read().decode("utf-8", errors="replace")
        code = process.wait(timeout=900)
        if code:
            raise MangaDexIngestError("rclone rcat failed: " + stderr[-1000:])
    local_md5 = digest.hexdigest()
    remote_hash = _remote_md5(remote_path)
    if remote_hash != local_md5:
        raise MangaDexIngestError("MEGA checksum mismatch: " + remote_path)
    return {"remote_path": remote_path, "size_bytes": size,
            "md5": local_md5, "verified": True,
            "already_archived": bool(already_exists)}


def _upload_json_manifest(manifest, remote_path):
    encoded = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\\n").encode("utf-8")
    digest = hashlib.md5(encoded).hexdigest()
    _rclone(["rcat", remote_path], input_bytes=encoded, timeout=180)
    if _remote_md5(remote_path) != digest:
        raise MangaDexIngestError("MEGA manifest checksum mismatch.")
    return remote_path


def archive_mangadex_chapter(title, chapter_number, *, manga_id=None,
                             language=None, remote_root="mega:ManhwaAutomation"):
    """Archive a MangaDex chapter directly to MEGA; no panel image touches disk."""
    if not remote_root or ":" not in remote_root:
        raise MangaDexIngestError("remote_root must be an rclone remote, e.g. mega:ManhwaAutomation")
    manga = _find_manga(title, manga_id)
    manga_id = manga["id"]
    manga_titles = manga.get("attributes", {}).get("title", {})
    canonical_title = next(iter(manga_titles.values()), title)
    chapter = _find_chapter(manga_id, chapter_number, language)
    attributes = chapter.get("attributes", {})
    actual_language = attributes.get("translatedLanguage", "unknown")
    if language and actual_language != language:
        raise MangaDexIngestError("MangaDex selected an unexpected chapter language.")
    chapter_id = chapter["id"]

    server = _api_json(API_BASE + "/at-home/server/" + chapter_id)
    base_url = server["baseUrl"].rstrip("/")
    chapter_data = server["chapter"]
    chapter_hash = chapter_data["hash"]
    page_names = chapter_data.get("data") or []
    if not page_names:
        raise MangaDexIngestError("MangaDex chapter has no original page files.")

    series_component = safe_remote_component(canonical_title)
    chapter_component = safe_remote_component("ch" + str(chapter_number))
    root = remote_root.rstrip("/") + "/source/" + series_component + "/" + chapter_component
    version_root = root + "/" + chapter_id
    pages_root = version_root + "/pages"
    _rclone(["mkdir", pages_root])

    existing = set(filter(None, _rclone(
        ["lsf", "--files-only", pages_root], timeout=120
    ).splitlines()))
    archived = []
    for index, original_name in enumerate(page_names, start=1):
        extension = _safe_extension(original_name)
        filename = "panel_%04d%s" % (index, extension)
        remote_path = pages_root + "/" + filename
        is_existing = filename in existing
        last_error = None
        result = None
        for quality in ("data", "data-saver"):
            url = base_url + "/" + quality + "/" + chapter_hash + "/" + original_name
            try:
                response = _api_json(url, stream=True)
                result = _stream_response_to_mega(
                    response, remote_path, already_exists=is_existing
                )
                break
            except Exception as exc:
                last_error = exc
                if is_existing:
                    # Do not overwrite archived originals if source bytes changed.
                    raise MangaDexIngestError(
                        "Existing MEGA original differs or cannot be verified: " +
                        remote_path
                    ) from exc
        if result is None:
            raise MangaDexIngestError(
                "Could not archive page %d: %s" % (index, last_error)
            ) from last_error
        archived.append({
            "page_index": index, "source_filename": original_name,
            "filename": filename, **result,
        })

    manifest = {
        "schema_version": 1,
        "source": "MangaDex",
        "mangadex_api": API_BASE,
        "manga_id": manga_id,
        "manga_title": canonical_title,
        "chapter_id": chapter_id,
        "chapter_number": attributes.get("chapter", str(chapter_number)),
        "volume": attributes.get("volume"),
        "language": actual_language,
        "group_ids": attributes.get("groups", []),
        "page_count": len(archived),
        "page_order": "MangaDex At-Home data array order (1-based)",
        "pages": archived,
        "archive_status": "verified",
        "storage": "MEGA",
        "local_panel_files_created": False,
    }
    manifest_path = version_root + "/chapter_manifest.json"
    _upload_json_manifest(manifest, manifest_path)
    return {
        "status": "archived",
        "title": canonical_title,
        "chapter": manifest["chapter_number"],
        "language": actual_language,
        "page_count": len(archived),
        "verified_page_count": sum(1 for page in archived if page["verified"]),
        "remote_directory": pages_root,
        "manifest_path": manifest_path,
        "local_panel_files_created": False,
    }
