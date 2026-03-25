"""
panel_fetcher.py
Fetches ALL panels for a manhwa chapter via MangaDex API.
Accepts a manhwa dict (with optional mangadex_id) or a plain title string.

Key behavior:
  - Fetches EVERY translation of the target chapter number (no language filter)
  - Paginates exhaustively through all results — no 20-item cap
  - Picks the version with the MOST pages every time
  - Caches locally; auto-clears bad caches < 10 panels
"""

import os
import re
import time
import requests

from modules.paths import PANELS_DIR

API_BASE       = "https://api.mangadex.org"
HEADERS        = {"User-Agent": "ManhwaRecapBot/1.0", "Accept": "application/json"}
MAX_RETRIES    = 3
RETRY_DELAY    = 2
DOWNLOAD_DELAY = 0.4


def _safe_name(title):
    return re.sub(r"[^a-zA-Z0-9_]", "_", title)


def _get(url, params=None, timeout=20):
    for attempt in range(MAX_RETRIES):
        try:
            r = requests.get(url, params=params, headers=HEADERS, timeout=timeout)
            r.raise_for_status()
            return r
        except Exception as e:
            if attempt < MAX_RETRIES - 1:
                time.sleep(RETRY_DELAY)
            else:
                raise


def _load_cache(ch_dir):
    if not os.path.exists(ch_dir):
        return []
    return sorted([
        os.path.join(ch_dir, f)
        for f in os.listdir(ch_dir)
        if re.match(r"panel_\d+\.", f)
        and os.path.getsize(os.path.join(ch_dir, f)) > 500
    ])


def _fetch_all_pages(url, base_params, page_size=100):
    """Paginate through ALL results for any MangaDex endpoint."""
    results = []
    offset  = 0
    while True:
        params = {**base_params, "limit": page_size, "offset": offset}
        data   = _get(url, params=params).json()
        batch  = data.get("data", [])
        results.extend(batch)
        total  = data.get("total", 0)
        offset += len(batch)
        if not batch or offset >= total:
            break
    return results


def _find_manga_id(title):
    r = _get(f"{API_BASE}/manga", params={
        "title": title, "limit": 5, "order[relevance]": "desc"
    }).json()
    if not r.get("data"):
        raise ValueError(f"Manga not found: '{title}'")
    manga = r["data"][0]
    found = next(iter(manga["attributes"]["title"].values()), title)
    return manga["id"], found


def _find_best_chapter(manga_id, chapter_number, title):
    """
    Exhaustively fetch EVERY translation of the target chapter number
    across ALL languages, then return the one with the most pages.

    Steps:
      1. Try common number formats ("1", "1.0", "01") — paginate ALL results
      2. If nothing found, scan every chapter in the manga and fuzzy-match
      3. Last resort: positional index
    """
    ch_int  = int(chapter_number)
    formats = list(dict.fromkeys([str(ch_int), str(float(ch_int)), f"{ch_int:02d}"]))

    all_candidates = []

    for fmt in formats:
        print(f"[PanelFetcher] Searching ch '{fmt}' across all languages...")
        results = _fetch_all_pages(
            f"{API_BASE}/chapter",
            {"manga": manga_id, "chapter": fmt, "order[chapter]": "asc"}
        )
        all_candidates.extend(results)
        if results:
            print(f"  → {len(results)} translation(s) found for format '{fmt}'")

    if all_candidates:
        # Deduplicate by chapter ID
        seen, unique = set(), []
        for ch in all_candidates:
            if ch["id"] not in seen:
                seen.add(ch["id"])
                unique.append(ch)

        best  = max(unique, key=lambda c: c.get("attributes", {}).get("pages", 0))
        pages = best["attributes"].get("pages", "?")
        lang  = best["attributes"].get("translatedLanguage", "?")
        print(f"[PanelFetcher] ✅ Best version: {pages} pages [{lang}] "
              f"(chose from {len(unique)} total translations)")
        return best

    # Fallback: scan every chapter in the manga
    print(f"[PanelFetcher] No exact match — scanning ALL chapters in manga...")
    all_chapters = _fetch_all_pages(
        f"{API_BASE}/chapter",
        {"manga": manga_id, "order[chapter]": "asc"}
    )

    if not all_chapters:
        raise ValueError(f"No chapters found for '{title}'")

    target = float(chapter_number)
    fuzzy  = [
        ch for ch in all_chapters
        if (lambda v: abs(float(v) - target) < 0.5 if v else False)(
            ch.get("attributes", {}).get("chapter", "")
        )
    ]

    if fuzzy:
        best  = max(fuzzy, key=lambda c: c.get("attributes", {}).get("pages", 0))
        pages = best["attributes"].get("pages", "?")
        lang  = best["attributes"].get("translatedLanguage", "?")
        print(f"[PanelFetcher] ✅ Fuzzy match: {pages} pages [{lang}]")
        return best

    # Absolute last resort: index position
    idx = max(0, ch_int - 1)
    ch  = all_chapters[idx] if idx < len(all_chapters) else all_chapters[0]
    print(f"[PanelFetcher] ⚠️  Index fallback: ch='{ch['attributes'].get('chapter','?')}'")
    return ch


def _download_panels(chapter_id, ch_dir):
    server       = _get(f"{API_BASE}/at-home/server/{chapter_id}", timeout=20).json()
    base_url     = server["baseUrl"]
    chapter_hash = server["chapter"]["hash"]
    pages        = server["chapter"]["data"]
    total        = len(pages)

    print(f"[PanelFetcher] Downloading {total} panels...")
    os.makedirs(ch_dir, exist_ok=True)
    local_paths = []

    for i, page_file in enumerate(pages):
        ext  = os.path.splitext(page_file)[1].lower() or ".jpg"
        dest = os.path.join(ch_dir, f"panel_{i+1:03d}{ext}")

        if os.path.exists(dest) and os.path.getsize(dest) > 500:
            local_paths.append(dest)
            print(f"  [{i+1:03d}/{total}] ✓ cached")
            continue

        downloaded = False
        for quality in ["data", "data-saver"]:
            url = f"{base_url}/{quality}/{chapter_hash}/{page_file}"
            for attempt in range(MAX_RETRIES):
                try:
                    resp = requests.get(url, timeout=30, headers=HEADERS)
                    if resp.status_code == 200 and len(resp.content) > 500:
                        with open(dest, "wb") as f:
                            f.write(resp.content)
                        local_paths.append(dest)
                        print(f"  [{i+1:03d}/{total}] ✅ {len(resp.content)//1024}KB")
                        downloaded = True
                        break
                except Exception:
                    if attempt < MAX_RETRIES - 1:
                        time.sleep(RETRY_DELAY)
            if downloaded:
                break

        if not downloaded:
            print(f"  [{i+1:03d}/{total}] ❌ failed")

        time.sleep(DOWNLOAD_DELAY)

    return sorted(local_paths)


def fetch_chapter_panels(manhwa_title_or_dict, chapter_number):
    """
    Main entry point.
    Pass a manhwa dict (uses mangadex_id directly) or a plain title string.
    Returns sorted list of local panel image paths.
    """
    if isinstance(manhwa_title_or_dict, dict):
        manhwa_title = manhwa_title_or_dict["title"]
        hardcoded_id = manhwa_title_or_dict.get("mangadex_id")
    else:
        manhwa_title = manhwa_title_or_dict
        hardcoded_id = None

    safe   = _safe_name(manhwa_title)
    ch_dir = os.path.join(PANELS_DIR, safe, f"ch{int(chapter_number):03d}")

    cached = _load_cache(ch_dir)
    if cached and len(cached) >= 10:
        print(f"[PanelFetcher] ✅ {len(cached)} cached panels — {manhwa_title} Ch.{chapter_number}")
        return cached
    elif cached:
        print(f"[PanelFetcher] ⚠️  Only {len(cached)} panels cached — clearing and re-fetching...")
        import shutil
        shutil.rmtree(ch_dir, ignore_errors=True)

    print(f"\n[PanelFetcher] 📥 {manhwa_title} — Chapter {chapter_number}")

    try:
        if hardcoded_id:
            manga_id = hardcoded_id
            print(f"[PanelFetcher] Using ID: {manga_id[:8]}...")
        else:
            manga_id, found = _find_manga_id(manhwa_title)
            print(f"[PanelFetcher] Found: '{found}' ({manga_id[:8]}...)")

        chapter    = _find_best_chapter(manga_id, chapter_number, manhwa_title)
        chapter_id = chapter["id"]
        panels     = _download_panels(chapter_id, ch_dir)

        if not panels:
            raise ValueError("No panels downloaded")

        print(f"[PanelFetcher] ✅ {len(panels)} panels ready")
        return panels

    except Exception as e:
        print(f"[PanelFetcher] ❌ Error: {e}")
        partial = _load_cache(ch_dir)
        if partial:
            print(f"[PanelFetcher] ⚠️  Returning {len(partial)} partial panels")
            return partial
        return []
