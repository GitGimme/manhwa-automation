"""
youtube_uploader.py
Uploads manhwa recap videos to YouTube.
- upload_longform(): full 1-hour video as standard YouTube video
- upload_short(): 30-second clip as YouTube Short
- set_thumbnail(): set custom thumbnail on an uploaded video
"""

import os
import pickle
from dotenv import load_dotenv
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

load_dotenv(os.path.join(os.path.dirname(__file__), "..", "config", ".env"))

CREDENTIALS_FILE = os.path.join(os.path.dirname(__file__), "..", "config", "youtube_credentials.json")
TOKEN_FILE       = os.path.join(os.path.dirname(__file__), "..", "config", "token.pickle")
SCOPES           = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",  # needed for thumbnail upload
]


def _get_youtube_service():
    creds = None
    if os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE, "rb") as f:
            creds = pickle.load(f)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0, open_browser=False)
        with open(TOKEN_FILE, "wb") as f:
            pickle.dump(creds, f)
    return build("youtube", "v3", credentials=creds)


def _do_upload(youtube, video_path, title, description, tags, is_short=False):
    """Internal upload helper. Returns (video_url, video_id) or (None, None)."""
    body = {
        "snippet": {
            "title": title[:100],
            "description": description,
            "tags": tags,
            "categoryId": "24"
        },
        "status": {
            "privacyStatus": "public",
            "selfDeclaredMadeForKids": False
        }
    }
    media   = MediaFileUpload(video_path, mimetype="video/mp4", resumable=True)
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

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
    print(f"[YouTube] ✅ Uploaded: {url}")
    return url, video_id


def set_thumbnail(video_id, thumbnail_path):
    """
    Set a custom thumbnail on an already-uploaded YouTube video.
    Requires youtube.force-ssl scope.
    Returns True on success, False on failure.
    """
    if not video_id or not thumbnail_path or not os.path.exists(thumbnail_path):
        print(f"[YouTube] ⚠️  Thumbnail skipped — missing video_id or file")
        return False
    try:
        youtube = _get_youtube_service()
        media   = MediaFileUpload(thumbnail_path, mimetype="image/jpeg", resumable=False)
        youtube.thumbnails().set(videoId=video_id, media_body=media).execute()
        print(f"[YouTube] ✅ Thumbnail set: {os.path.basename(thumbnail_path)}")
        return True
    except Exception as e:
        print(f"[YouTube] ⚠️  Thumbnail upload failed: {e}")
        return False


def upload_longform(video_path, manhwa, chapter_number, chapter_range=None):
    """
    Upload the full ~1 hour chapter recap as a standard YouTube video.
    Returns (video_url, video_id) or (None, None).
    """
    try:
        youtube = _get_youtube_service()
        title = f"{manhwa['title']} Chapter {chapter_number} FULL Recap | Deep Dive Story Summary"
        description = (
            f"📖 {manhwa['title']} — Chapter {chapter_number} Full Deep Dive Recap\n\n"
            f"Written by: {manhwa['author']}\n"
            f"Art by: {manhwa['artist']}\n"
            f"Genre: {manhwa['genre']}\n\n"
            f"{manhwa['description']}\n\n"
            f"In this video we break down EVERY moment of Chapter {chapter_number} of {manhwa['title']} "
            f"— scene by scene, with full analysis of character motivations, world-building, and key plot points. "
            f"No detail skipped.\n\n"
            f"🔔 Subscribe for daily manhwa deep dives!\n\n"
            f"#manhwa #manhwarecap #{manhwa['title'].replace(' ', '')} #webtoon #anime #recap #deepdive"
        )
        tags = [
            manhwa["title"], "manhwa recap", "manhwa deep dive", "webtoon recap",
            f"{manhwa['title']} chapter {chapter_number}", "manhwa explained",
            "anime recap", "manhwa story", manhwa["author"], "korean manhwa",
            manhwa["genre"].split(",")[0].strip(), "full recap"
        ]
        return _do_upload(youtube, video_path, title, description, tags, is_short=False)
    except Exception as e:
        print(f"[YouTube] Long-form upload failed: {e}")
        return None, None


def upload_short(video_path, manhwa, chapter_number, clip_number, total_clips):
    """
    Upload a 30-second clip as a YouTube Short.
    Returns (video_url, video_id) or (None, None).
    """
    try:
        youtube = _get_youtube_service()
        title = (
            f"{manhwa['title']} Ch.{chapter_number} Recap Clip {clip_number}/{total_clips} #Shorts"
        )
        description = (
            f"📖 {manhwa['title']} Chapter {chapter_number} — Clip {clip_number} of {total_clips}\n\n"
            f"Watch the full deep dive recap on our channel!\n\n"
            f"#manhwa #shorts #{manhwa['title'].replace(' ', '')} #webtoon #anime #manhwarecap #fyp"
        )
        tags = [
            manhwa["title"], "manhwa", "shorts", "youtubeshorts", "webtoon",
            "manhwa recap", "anime", f"{manhwa['title']} chapter {chapter_number}",
            "manhwa shorts", "korean manhwa"
        ]
        return _do_upload(youtube, video_path, title, description, tags, is_short=True)
    except Exception as e:
        print(f"[YouTube] Short clip {clip_number} upload failed: {e}")
        return None, None


# Keep backward compat
def upload_to_youtube(video_path, manhwa, chapter_number, part_number=None, total_parts=None):
    url, _ = upload_longform(video_path, manhwa, chapter_number)
    return url


if __name__ == "__main__":
    print("[YouTube] Authenticating...")
    youtube = _get_youtube_service()
    print("[YouTube] Auth successful! token.pickle saved.")
    print("[YouTube] You can now run main.py and uploads will work.")
