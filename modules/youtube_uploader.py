"""
youtube_uploader.py
Uploads manhwa recap videos to YouTube.

New upload pipeline:
  Step A — upload_segment()     : each 15-min segment, private + scheduled
  Step B — upload_full_video()  : full concatenated video, public + playlist
  Step C — cut_energy_clips()   : 2-3 shorts per segment from loudest moments
            upload_short_clip() : each short as public YouTube Short
  Step D — TikTok upload handled in main.py via tiktok_uploader

Legacy functions kept for backward compatibility:
  upload_longform(), upload_short(), upload_to_youtube()
"""

import os
import re
import pickle
import subprocess
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "config", ".env"))

try:
    from modules.paths import VAULT_ROOT
except ImportError:
    from paths import VAULT_ROOT

CREDENTIALS_FILE = os.path.join(
    os.path.dirname(__file__), "..", "config", "youtube_credentials.json"
)
# Token lives in VAULT_ROOT/config so it's accessible from both Pi and IONOS
TOKEN_FILE = os.path.join(VAULT_ROOT, "config", "token.pickle")
SCOPES = [
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
]


# ── Auth ──────────────────────────────────────────────────────────────────────

def _get_youtube_service():
    creds = None
    if os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE, "rb") as f:
            creds = pickle.load(f)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow  = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0, open_browser=False)
        with open(TOKEN_FILE, "wb") as f:
            pickle.dump(creds, f)
    return build("youtube", "v3", credentials=creds)


# ── Core upload helper ────────────────────────────────────────────────────────

def _do_upload(youtube, video_path, title, description, tags, is_short=False,
               privacy="public", publish_at=None):
    """
    Internal upload helper.
    Returns (video_url, video_id) or (None, None).
    """
    status_body = {
        "privacyStatus":             privacy,
        "selfDeclaredMadeForKids":   False,
    }
    if publish_at:
        status_body["publishAt"] = publish_at

    body = {
        "snippet": {
            "title":       title[:100],
            "description": description,
            "tags":        tags,
            "categoryId":  "24",
        },
        "status": status_body,
    }
    media   = MediaFileUpload(video_path, mimetype="video/mp4", resumable=True)
    request = youtube.videos().insert(
        part="snippet,status", body=body, media_body=media
    )

    print(f"[YouTube] Uploading: {title}")
    response = None
    while response is None:
        status, response = request.next_chunk()
        if status:
            print(f"[YouTube] Progress: {int(status.progress() * 100)}%")

    video_id = response.get("id")
    if is_short:
        url = f"https://www.youtube.com/shorts/{video_id}"
    else:
        url = f"https://www.youtube.com/watch?v={video_id}"
    print(f"[YouTube] Uploaded: {url}")
    return url, video_id


# ── Scheduling helpers ────────────────────────────────────────────────────────

def get_next_schedule_slots(n, gap_hours=2):
    """
    Return n datetime slots (UTC) spaced gap_hours apart,
    starting from the next round hour after now.

    Example: now=22:47 → slots are 23:00, 01:00, 03:00, ...
    """
    now = datetime.now(timezone.utc)
    # Round up to the next full hour
    if now.minute == 0 and now.second == 0 and now.microsecond == 0:
        first = now + timedelta(hours=1)
    else:
        first = (now + timedelta(hours=1)).replace(
            minute=0, second=0, microsecond=0
        )
    return [first + timedelta(hours=i * gap_hours) for i in range(n)]


# ── Title / hook helpers ──────────────────────────────────────────────────────

def _extract_hook(narration):
    """
    Pick the most dramatic sentence from narration to use as a title hook.
    Scores sentences by dramatic keyword density + length.
    """
    if not narration:
        return ""

    sentences = re.split(r"(?<=[.!?])\s+", narration.strip())
    sentences = [s.strip() for s in sentences if len(s.strip()) > 20]
    if not sentences:
        return narration[:80].strip()

    dramatic_words = {
        "death", "dead", "alive", "alone", "only", "never", "die", "killed",
        "survived", "trap", "escape", "monster", "danger", "risk", "edge",
        "final", "last", "first", "strongest", "weakest", "impossible",
        "betrayed", "secret", "truth", "lie", "power", "chose", "sacrifice",
        "dungeon", "hunter", "shadow", "gate", "boss", "rank", "awakened",
    }

    def score(s):
        words = re.findall(r"\w+", s.lower())
        drama = sum(1 for w in words if w in dramatic_words)
        return drama * 2 + len(s) / 50

    best = max(sentences, key=score)
    if len(best) > 75:
        best = best[:72].rstrip() + "..."
    return best


def _segment_title(manhwa, chapter, part_num, total_parts, narration=""):
    """Build title for a segment video."""
    hook = _extract_hook(narration)
    if hook:
        base = f"{hook} — {manhwa['title']} Ch.{chapter} — Part {part_num} of {total_parts} | Manhwa Recap"
    else:
        base = f"{manhwa['title']} Ch.{chapter} — Part {part_num} of {total_parts} | Manhwa Recap"
    return base[:100]


def _full_video_title(manhwa, chapter, total_parts, duration_mins):
    """Build title for the full concatenated video."""
    return (
        f"{manhwa['title']} Ch.{chapter} Complete Recap "
        f"({total_parts} Parts, {duration_mins} min) | Manhwa Recap"
    )[:100]


# ── Playlist helpers ──────────────────────────────────────────────────────────

def _get_or_create_playlist(youtube, manhwa_title):
    """
    Find an existing playlist with the manhwa title, or create one.
    Returns playlist_id or None.
    """
    try:
        resp = youtube.playlists().list(
            part="snippet", mine=True, maxResults=50
        ).execute()
        for item in resp.get("items", []):
            if item["snippet"]["title"].lower() == manhwa_title.lower():
                return item["id"]

        # Create new playlist
        result = youtube.playlists().insert(
            part="snippet,status",
            body={
                "snippet": {
                    "title":       manhwa_title,
                    "description": f"All recap videos for {manhwa_title}",
                },
                "status": {"privacyStatus": "public"},
            },
        ).execute()
        playlist_id = result["id"]
        print(f"[YouTube] Created playlist: {manhwa_title} ({playlist_id})")
        return playlist_id
    except Exception as e:
        print(f"[YouTube] Playlist lookup/create failed: {e}")
        return None


def _add_to_playlist(youtube, video_id, playlist_id):
    """Add a video to a playlist."""
    try:
        youtube.playlistItems().insert(
            part="snippet",
            body={
                "snippet": {
                    "playlistId": playlist_id,
                    "resourceId": {
                        "kind":    "youtube#video",
                        "videoId": video_id,
                    },
                }
            },
        ).execute()
        print(f"[YouTube] Added to playlist")
        return True
    except Exception as e:
        print(f"[YouTube] Playlist add failed: {e}")
        return False


# ── Audio energy helpers ──────────────────────────────────────────────────────

def _get_audio_duration(audio_path):
    """Return audio duration in seconds."""
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", audio_path],
            capture_output=True, text=True, timeout=10,
        )
        return float(r.stdout.strip())
    except Exception:
        return 0.0


def _get_audio_mean_volume(audio_path):
    """Return mean volume of audio in dB. Returns -100.0 on failure."""
    try:
        r = subprocess.run(
            ["ffmpeg", "-i", audio_path, "-af", "volumedetect",
             "-f", "null", "/dev/null"],
            capture_output=True, text=True, timeout=30,
        )
        for line in r.stderr.splitlines():
            if "mean_volume:" in line:
                return float(line.split("mean_volume:")[1].split("dB")[0].strip())
    except Exception:
        pass
    return -100.0


# ── Step A: Segment upload (private + scheduled) ──────────────────────────────

def upload_segment(video_path, manhwa, chapter, part_num, total_parts,
                   scheduled_time=None, narration=""):
    """
    Upload one 15-minute segment video.
    - If scheduled_time is given: private with publishAt (scheduled)
    - Falls back to immediate public upload on scheduling failure

    Returns (url, video_id, actual_scheduled_time) or (None, None, None).
    """
    try:
        youtube = _get_youtube_service()
        title   = _segment_title(manhwa, chapter, part_num, total_parts, narration)

        description = (
            f"📖 {manhwa['title']} — Chapter {chapter}, "
            f"Part {part_num} of {total_parts}\n\n"
            f"Full chapter recap — all parts available on this channel!\n\n"
            f"Author: {manhwa.get('author', 'Unknown')}\n"
            f"Genre:  {manhwa.get('genre', 'Manhwa')}\n\n"
            f"{manhwa.get('description', '')[:300]}\n\n"
            f"🔔 Subscribe for daily manhwa recaps!\n\n"
            f"#{manhwa['title'].replace(' ', '')} #manhwa #manhwarecap "
            f"#webtoon #anime #recap"
        )
        tags = [
            manhwa["title"], "manhwa recap", "webtoon recap",
            f"{manhwa['title']} chapter {chapter}",
            "manhwa explained", "anime recap", "korean manhwa",
            manhwa.get("genre", "manhwa").split(",")[0].strip(),
        ]

        if scheduled_time:
            try:
                publish_at = scheduled_time.strftime("%Y-%m-%dT%H:%M:%S.000Z")
                url, video_id = _do_upload(
                    youtube, video_path, title, description, tags,
                    is_short=False, privacy="private", publish_at=publish_at,
                )
                if url:
                    print(f"[YouTube] Segment {part_num} scheduled → {publish_at}")
                    return url, video_id, scheduled_time
            except Exception as e:
                print(f"[YouTube] Scheduling failed: {e} — falling back to public")

        # Fallback: immediate public
        url, video_id = _do_upload(
            youtube, video_path, title, description, tags,
            is_short=False, privacy="public",
        )
        return url, video_id, None

    except Exception as e:
        print(f"[YouTube] Segment {part_num} upload failed: {e}")
        return None, None, None


# ── Step B: Full video upload (public + playlist) ─────────────────────────────

def upload_full_video(video_path, manhwa, chapter, total_parts, duration_mins,
                      segments_info=None):
    """
    Upload the full concatenated video as an immediate public video.
    Adds it to a playlist named after the manhwa.

    Returns (url, video_id) or (None, None).
    """
    try:
        youtube = _get_youtube_service()
        title   = _full_video_title(manhwa, chapter, total_parts, duration_mins)

        # Build parts list for description
        parts_desc = ""
        if segments_info:
            parts_desc = "\n\n📋 Chapter Parts:\n"
            for seg in segments_info:
                part_num = seg.get("index", 0) + 1
                yt_url   = seg.get("youtube_url", "")
                sched    = seg.get("scheduled_time", "")
                if sched:
                    parts_desc += f"  Part {part_num}: {yt_url} — Live: {sched}\n"
                else:
                    parts_desc += f"  Part {part_num}: {yt_url}\n"

        description = (
            f"📖 {manhwa['title']} — Chapter {chapter} COMPLETE Recap\n\n"
            f"All {total_parts} parts in one video! {duration_mins} minutes total.\n"
            f"{parts_desc}\n"
            f"Author: {manhwa.get('author', 'Unknown')}\n"
            f"Genre:  {manhwa.get('genre', 'Manhwa')}\n\n"
            f"{manhwa.get('description', '')[:300]}\n\n"
            f"🔔 Subscribe for daily manhwa recaps!\n\n"
            f"#{manhwa['title'].replace(' ', '')} #manhwa #manhwarecap "
            f"#webtoon #anime #fullrecap #manhwasummary"
        )
        tags = [
            manhwa["title"], "manhwa recap", "full recap", "webtoon recap",
            f"{manhwa['title']} chapter {chapter}",
            "manhwa explained", "anime recap", "korean manhwa",
            manhwa.get("genre", "manhwa").split(",")[0].strip(),
        ]

        url, video_id = _do_upload(
            youtube, video_path, title, description, tags,
            is_short=False, privacy="public",
        )

        if video_id:
            playlist_id = _get_or_create_playlist(youtube, manhwa["title"])
            if playlist_id:
                _add_to_playlist(youtube, video_id, playlist_id)

        return url, video_id

    except Exception as e:
        print(f"[YouTube] Full video upload failed: {e}")
        return None, None


# ── Step C: Energy-based short clip cutting ───────────────────────────────────

def cut_energy_clips(video_path, audio_paths, out_dir, run_id,
                     segment_idx=0, n_clips=2, clip_duration=30):
    """
    Cut n_clips 30-second clips from the loudest (highest audio energy) moments
    in the segment video.

    Returns list of clip paths.
    """
    if not audio_paths or not os.path.exists(video_path):
        return []

    os.makedirs(out_dir, exist_ok=True)

    # Compute cumulative start times and per-scene mean volume
    scene_info = []
    cumulative = 0.0
    for i, ap in enumerate(audio_paths):
        dur = _get_audio_duration(ap) if ap and os.path.exists(ap) else 0.0
        vol = _get_audio_mean_volume(ap) if ap and os.path.exists(ap) else -100.0
        scene_info.append({
            "idx":      i,
            "start":    cumulative,
            "duration": dur,
            "volume":   vol,
        })
        cumulative += dur

    # Pick top n_clips by volume, re-sort by timestamp for natural order
    by_volume = sorted(scene_info, key=lambda x: x["volume"], reverse=True)
    top       = sorted(by_volume[:n_clips], key=lambda x: x["start"])

    clips = []
    for info in top:
        clip_name = (
            f"{run_id}_seg{segment_idx:02d}_s{info['idx']:03d}_short.mp4"
        )
        clip_path = os.path.join(out_dir, clip_name)

        if os.path.exists(clip_path) and os.path.getsize(clip_path) > 10000:
            clips.append(clip_path)
            continue

        r = subprocess.run([
            "ffmpeg", "-y", "-loglevel", "error",
            "-ss", str(info["start"]),
            "-i", video_path,
            "-t", str(clip_duration),
            "-c", "copy", clip_path,
        ], capture_output=True, timeout=60)

        if r.returncode == 0 and os.path.exists(clip_path) and \
                os.path.getsize(clip_path) > 10000:
            clips.append(clip_path)

    return clips


# ── Step C: Short clip upload ─────────────────────────────────────────────────

def upload_short_clip(video_path, manhwa, chapter, narration="", short_index=1):
    """
    Upload a vertical 1080x1920 clip as a public YouTube Short.
    Video must already be 1080x1920 before calling this function.

    Returns (url, video_id) or (None, None).
    """
    try:
        youtube = _get_youtube_service()
        hook    = _extract_hook(narration)
        title   = (
            f"{hook} #Shorts #Manhwa #{manhwa['title'].replace(' ', '')}"
            if hook else
            f"{manhwa['title']} Ch.{chapter} Recap #{short_index} #Shorts #Manhwa"
        )
        title = title[:100]

        description = (
            f"📖 {manhwa['title']} Chapter {chapter} — recap clip\n\n"
            f"Watch the full deep dive on our channel!\n\n"
            f"#manhwa #shorts #{manhwa['title'].replace(' ', '')} "
            f"#webtoon #anime #manhwarecap #fyp #viral"
        )
        tags = [
            "shorts", "manhwa", "anime", "recap",
            manhwa["title"], "fyp", "viral",
            "manhwarecap", "webtoon", "korean manhwa",
        ]

        status_body = {
            "privacyStatus":           "public",
            "selfDeclaredMadeForKids": False,
        }
        body = {
            "snippet": {
                "title":       title,
                "description": description,
                "tags":        tags,
                "categoryId":  "22",
            },
            "status": status_body,
        }
        media   = MediaFileUpload(video_path, mimetype="video/mp4", resumable=True)
        request = youtube.videos().insert(
            part="snippet,status", body=body, media_body=media
        )
        print(f"[YouTube] Uploading Short: {title}")
        response = None
        while response is None:
            status, response = request.next_chunk()
            if status:
                print(f"[YouTube] Progress: {int(status.progress() * 100)}%")

        video_id = response.get("id")
        url      = f"https://www.youtube.com/shorts/{video_id}"
        print(f"[YouTube] Short uploaded: {url}")
        return url, video_id

    except Exception as e:
        print(f"[YouTube] Short clip {short_index} upload failed: {e}")
        return None, None


# ── Thumbnail ─────────────────────────────────────────────────────────────────

def set_thumbnail(video_id, thumbnail_path):
    """
    Set a custom thumbnail on an already-uploaded YouTube video.
    Returns True on success, False on failure.
    """
    if not video_id or not thumbnail_path or not os.path.exists(thumbnail_path):
        print(f"[YouTube] Thumbnail skipped — missing video_id or file")
        return False
    try:
        youtube = _get_youtube_service()
        media   = MediaFileUpload(
            thumbnail_path, mimetype="image/jpeg", resumable=False
        )
        youtube.thumbnails().set(videoId=video_id, media_body=media).execute()
        print(f"[YouTube] Thumbnail set: {os.path.basename(thumbnail_path)}")
        return True
    except Exception as e:
        print(f"[YouTube] Thumbnail upload failed: {e}")
        return False


# ── Legacy / backward-compat functions ───────────────────────────────────────

def upload_longform(video_path, manhwa, chapter_number, chapter_range=None):
    """
    Legacy: upload the full chapter recap as a standard public YouTube video.
    Returns (video_url, video_id) or (None, None).
    """
    try:
        youtube = _get_youtube_service()
        title = (
            f"{manhwa['title']} Chapter {chapter_number} "
            f"FULL Recap | Deep Dive Story Summary"
        )
        description = (
            f"📖 {manhwa['title']} — Chapter {chapter_number} Full Deep Dive Recap\n\n"
            f"Written by: {manhwa['author']}\n"
            f"Art by: {manhwa['artist']}\n"
            f"Genre: {manhwa['genre']}\n\n"
            f"{manhwa['description']}\n\n"
            f"In this video we break down EVERY moment of Chapter {chapter_number} "
            f"of {manhwa['title']} — scene by scene, with full analysis of character "
            f"motivations, world-building, and key plot points. No detail skipped.\n\n"
            f"🔔 Subscribe for daily manhwa deep dives!\n\n"
            f"#manhwa #manhwarecap #{manhwa['title'].replace(' ', '')} "
            f"#webtoon #anime #recap #deepdive"
        )
        tags = [
            manhwa["title"], "manhwa recap", "manhwa deep dive", "webtoon recap",
            f"{manhwa['title']} chapter {chapter_number}", "manhwa explained",
            "anime recap", "manhwa story", manhwa["author"], "korean manhwa",
            manhwa["genre"].split(",")[0].strip(), "full recap",
        ]
        return _do_upload(
            youtube, video_path, title, description, tags, is_short=False
        )
    except Exception as e:
        print(f"[YouTube] Long-form upload failed: {e}")
        return None, None


def upload_short(video_path, manhwa, chapter_number, clip_number, total_clips):
    """
    Legacy: upload a 30-second clip as a YouTube Short.
    Returns (video_url, video_id) or (None, None).
    """
    try:
        youtube = _get_youtube_service()
        title   = (
            f"{manhwa['title']} Ch.{chapter_number} "
            f"Recap Clip {clip_number}/{total_clips} #Shorts"
        )
        description = (
            f"📖 {manhwa['title']} Chapter {chapter_number} "
            f"— Clip {clip_number} of {total_clips}\n\n"
            f"Watch the full deep dive recap on our channel!\n\n"
            f"#manhwa #shorts #{manhwa['title'].replace(' ', '')} "
            f"#webtoon #anime #manhwarecap #fyp"
        )
        tags = [
            manhwa["title"], "manhwa", "shorts", "youtubeshorts", "webtoon",
            "manhwa recap", "anime",
            f"{manhwa['title']} chapter {chapter_number}",
            "manhwa shorts", "korean manhwa",
        ]
        return _do_upload(
            youtube, video_path, title, description, tags, is_short=True
        )
    except Exception as e:
        print(f"[YouTube] Short clip {clip_number} upload failed: {e}")
        return None, None


def upload_to_youtube(video_path, manhwa, chapter_number,
                      part_number=None, total_parts=None):
    """Legacy wrapper."""
    url, _ = upload_longform(video_path, manhwa, chapter_number)
    return url


if __name__ == "__main__":
    print("[YouTube] Authenticating...")
    youtube = _get_youtube_service()
    print("[YouTube] Auth successful! token.pickle saved.")
    print("[YouTube] You can now run main.py and uploads will work.")
