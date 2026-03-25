# Manhwa Recap Automation

Fully automated manhwa recap video pipeline. Generates AI-narrated, AI-illustrated chapter recap videos and uploads them to YouTube and TikTok.

## Manhwa Queue (in order)
1. Solo Leveling (50 chapters)
2. Tower of God (50 chapters)
3. Omniscient Reader (50 chapters)
4. Nano Machine (50 chapters)
5. Returner's Magic Should Be Special (50 chapters)

After 50 chapters of each, the system automatically moves to the next manhwa.

## Pipeline (9 Steps)
1. Load current manhwa + chapter from tracker
2. Generate scene-by-scene recap script (OpenRouter → Groq fallback)
3. Generate AI images per scene (Gemini → Pollinations fallback)
4. Generate narration audio per scene (ElevenLabs → pyttsx3 fallback)
5. Fetch background music (Freesound)
6. Build slideshow video with Ken Burns effect (FFmpeg)
7. Upload to YouTube
8. Upload to TikTok
9. Advance chapter tracker

## Setup

### 1. Install dependencies
```bash
pip install -r requirements.txt
playwright install chromium
```

### 2. Configure API keys
Edit `config/.env`:
```
OPENROUTER_API_KEY=sk-or-v1-xxx
GROQ_API_KEY=gsk_xxx
ELEVENLABS_API_KEY=sk_xxx
GEMINI_API_KEY=AIzaSy_xxx
FREESOUND_CLIENT_ID=xxx
FREESOUND_API_KEY=xxx
```

### 3. YouTube OAuth
- Place `youtube_credentials.json` in `config/`
- First run will open browser for OAuth login
- Token saved to `config/token.pickle`

### 4. TikTok Cookies
- Install Chrome extension: "Get cookies.txt LOCALLY"
- Go to tiktok.com while logged in
- Export cookies → save as `config/tiktok_cookies.txt`

## Run
```bash
python main.py
```

## Folder Structure
```
youtube_automation/
├── assets/
│   ├── audio/       ← scene narration clips
│   ├── images/      ← AI generated scene images
│   ├── music/       ← background music
│   └── output/      ← final MP4 videos
├── config/
│   ├── .env
│   ├── youtube_credentials.json
│   ├── token.pickle
│   ├── tiktok_cookies.txt
│   └── chapter_tracker.json   ← auto-generated, tracks progress
├── modules/
│   ├── chapter_tracker.py
│   ├── chapter_summarizer.py
│   ├── image_generator.py
│   ├── voice_generator.py
│   ├── music_fetcher.py
│   ├── video_builder.py
│   ├── youtube_uploader.py
│   └── tiktok_uploader.py
├── main.py
└── requirements.txt
```

## Notes
- Images: Gemini 2.0 Flash (500 free/day) → Pollinations.ai fallback (unlimited free)
- Video format: 1920x1080 landscape MP4 (YouTube long-form)
- The chapter_tracker.json is created automatically on first run
- To restart from a specific chapter, edit chapter_tracker.json manually
