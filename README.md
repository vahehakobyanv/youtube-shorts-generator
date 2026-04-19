# YouTube Shorts Generator

Turn any YouTube video into vertical 9:16 shorts with burned-in subtitles, AI-picked clip moments, viral hooks, and zoom effects. Built with FastAPI + ffmpeg + Whisper + local LLMs (Ollama).

## Features

- **Download & clip** any YouTube URL into 3 consecutive 30-second shorts, or let the AI pick the most interesting moments
- **Vertical formatting** — blurred backdrop letterbox (TikTok/Reels look) or face-centered crop
- **Subtitles** — Whisper transcription, keyword highlighting, 14 translation languages
- **Smart effects** — silence/pause removal, subtle zoom-in, optional watermark
- **Hooks + content plan** — local LLM via Ollama (free) with rule-based fallback
- **Async job queue** with live progress via Server-Sent Events
- **Auth** (JWT), per-user video library, Stripe subscriptions (free/pro), YouTube auto-upload
- **Chrome extension** for one-click "Create Shorts" on any YouTube page

## Prerequisites

- Python 3.12 (3.13 is blocked by whisper/torch wheel availability)
- `ffmpeg` + `ffprobe` on PATH — `brew install ffmpeg` on macOS
- **Optional** [Ollama](https://ollama.com) — free local LLM for hooks & content planning:
  ```
  brew install ollama && ollama serve & && ollama pull llama3.2
  ```

## Quick start

```bash
git clone <this-repo>
cd youtube_shorts_generator
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt

cp .env.example .env
# edit .env — at minimum set JWT_SECRET

.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

Open http://localhost:8000 — register an account, paste a YouTube URL, watch the live progress.

## Docker

```bash
docker build -t shorts-generator .
docker run --rm -p 8000:8000 \
  -e JWT_SECRET=$(python3 -c 'import secrets;print(secrets.token_urlsafe(32))') \
  -v $(pwd)/data:/app/data \
  -v $(pwd)/outputs:/app/outputs \
  shorts-generator
```

## Project layout

```
main.py                     FastAPI app + routes
services/
  shorts_service.py         Orchestrates the end-to-end pipeline
  youtube_service.py        yt-dlp download
  video_service.py          ffmpeg: cut, vertical, zoom, burn subs, watermark
  silence_service.py        ffmpeg silencedetect + concat
  face_service.py           OpenCV Haar cascade — face center detection
  subtitle_service.py       Whisper transcription + SRT post-processing
  translation_service.py    deep-translator for subtitle translation
  hook_service.py           Ollama + rule-based fallback
  content_plan_service.py   OpenAI (optional) + Ollama fallback
  ai_clip_service.py        Heuristic "interesting moment" scorer
  auth_service.py           bcrypt + PyJWT
  subscription_service.py   Stripe Checkout + webhooks
  upload/                   Modular YouTube / Instagram uploaders
  job_service.py            ThreadPoolExecutor queue w/ SQLite persistence
utils/
  db.py                     SQLite schema & connection
  time_utils.py             HH:MM:SS helpers
  cleanup.py                safe file unlink
static/index.html           Dashboard (vanilla JS + SSE)
extension/                  Chrome MV3 extension
```

## API

| Method | Path | Description |
|---|---|---|
| `POST /auth/register` | | `{email, password}` → `{access_token}` |
| `POST /auth/login` | | same |
| `GET /auth/me` | 🔒 | current user + plan |
| `POST /generate` | 🔒 | enqueue a shorts job, returns `job_id` |
| `GET /jobs/{id}` | 🔒 | current status + result |
| `GET /jobs/{id}/stream` | 🔒 | **SSE** stream of progress updates |
| `GET /auth/videos` | 🔒 | user's video library |
| `GET /videos/{id}/file` | 🔒 | download the mp4 |
| `GET /languages` | | supported subtitle languages |
| `POST /content-plan` | 🔒 | `{niche, count}` → structured ideas |
| `POST /subscribe` | 🔒 | Stripe checkout URL |
| `POST /stripe/webhook` | | signature-verified webhook |
| `GET /connect/{platform}` | 🔒 | start OAuth for YouTube upload |
| `POST /upload` | 🔒 | upload a generated video to YouTube |

## Configuration

See [`.env.example`](./.env.example). Core: `JWT_SECRET`. Everything else is optional and documented inline.

## License

MIT
