import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.security import OAuth2PasswordBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from services.auth_service import (
    AuthError,
    authenticate,
    issue_token,
    list_videos,
    register_user,
    verify_token,
)
from services.connection_service import (
    get_connection_tokens,
    list_connections,
    save_connection,
)
from services.content_plan_service import (
    ContentPlanError,
    generate_content_plan,
)
from services.job_service import (
    JobNotFoundError,
    enqueue_job,
    get_job,
    list_jobs,
    shutdown_workers,
    start_workers,
)
from services.subscription_service import (
    SubscriptionError,
    create_checkout_session,
    get_user_plan,
    handle_webhook,
)
from services.translation_service import SUPPORTED_LANGUAGES
from services.upload import UPLOADERS, UploadError, get_uploader
from utils.db import get_connection, init_schema

STATIC_DIR = Path(__file__).parent / "static"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI):
    init_schema()
    start_workers()
    try:
        yield
    finally:
        shutdown_workers()


app = FastAPI(
    title="YouTube Shorts Generator",
    version="0.1.0",
    lifespan=lifespan,
)

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login", auto_error=True)


def current_user(token: str = Depends(oauth2_scheme)) -> str:
    try:
        return verify_token(token)
    except AuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc


app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://www.youtube.com", "https://youtube.com"],
    allow_methods=["POST", "GET", "OPTIONS"],
    allow_headers=["Content-Type"],
)

class GenerateRequest(BaseModel):
    youtube_url: str
    start_time: str | None = None
    end_time: str | None = None
    watermark: bool = True
    auto: bool = False
    language: str | None = None       # e.g. "ru", "hy"; None = keep original
    vertical_mode: str = "blur"       # "blur" (backdrop) or "crop_face"
    silence_trim: bool = False        # cut long silences via ffmpeg silencedetect


class RegisterRequest(BaseModel):
    email: str
    password: str


class LoginRequest(BaseModel):
    email: str
    password: str


class UploadRequest(BaseModel):
    video_id: str
    platform: str
    title: str
    description: str = ""


class ContentPlanRequest(BaseModel):
    niche: str
    count: int = 30


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/languages")
def languages() -> dict:
    return {"languages": SUPPORTED_LANGUAGES}


@app.post("/auth/register")
def auth_register(payload: RegisterRequest) -> dict:
    try:
        token = register_user(payload.email, payload.password)
    except AuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"access_token": token, "token_type": "bearer"}


@app.post("/auth/login")
def auth_login(payload: LoginRequest) -> dict:
    try:
        token = authenticate(payload.email, payload.password)
    except AuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    return {"access_token": token, "token_type": "bearer"}


@app.get("/auth/me")
def auth_me(user_email: str = Depends(current_user)) -> dict:
    return {"email": user_email, "plan": get_user_plan(user_email)}


@app.get("/auth/videos")
def auth_videos(user_email: str = Depends(current_user)) -> dict:
    return {"videos": list_videos(user_email)}


@app.get("/videos/{video_id}/file")
def serve_video_file(
    video_id: str,
    user_email: str = Depends(current_user),
) -> FileResponse:
    """Serve a finished video to its owner — enables in-browser preview."""
    video_path = _video_path_for_user(video_id, user_email)
    if not Path(video_path).is_file():
        raise HTTPException(status_code=404, detail="File missing on disk")
    return FileResponse(
        video_path, media_type="video/mp4", filename=f"{video_id}.mp4"
    )


def _video_path_for_user(video_id: str, user_email: str) -> str:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT output_path FROM videos WHERE id = ? AND email = ?",
            (video_id, user_email.lower()),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Video not found")
    return row[0]


@app.get("/platforms")
def platforms() -> dict:
    return {"platforms": list(UPLOADERS.keys())}


@app.post("/content-plan")
def content_plan(
    payload: ContentPlanRequest,
    user_email: str = Depends(current_user),
) -> dict:
    logger.info(
        "/content-plan request: email=%s niche=%s count=%d",
        user_email, payload.niche, payload.count,
    )
    try:
        return generate_content_plan(payload.niche, payload.count)
    except ContentPlanError as exc:
        logger.warning("Content plan failed: %s", exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/connections")
def connections(user_email: str = Depends(current_user)) -> dict:
    return {"connections": list_connections(user_email)}


@app.get("/connect/{platform}")
def connect(platform: str, user_email: str = Depends(current_user)) -> dict:
    uploader = _resolve_uploader(platform)
    state = issue_token(user_email)  # signed; callback verifies ownership
    try:
        url = uploader.authorize_url(state)
    except UploadError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"authorize_url": url}


@app.get("/oauth/{platform}/callback")
def oauth_callback(platform: str, code: str = "", state: str = "") -> dict:
    if not code or not state:
        raise HTTPException(status_code=400, detail="Missing code or state")
    try:
        user_email = verify_token(state)
    except AuthError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid state: {exc}") from exc

    uploader = _resolve_uploader(platform)
    try:
        tokens = uploader.handle_callback(code)
    except UploadError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    save_connection(user_email, platform, tokens)
    return {"status": "connected", "platform": platform, "email": user_email}


@app.post("/upload")
def upload(
    payload: UploadRequest,
    user_email: str = Depends(current_user),
) -> dict:
    uploader = _resolve_uploader(payload.platform)
    tokens = get_connection_tokens(user_email, payload.platform)
    if not tokens:
        raise HTTPException(
            status_code=412,
            detail=f"Not connected to {payload.platform}. Visit /connect/{payload.platform} first.",
        )

    video_path = _video_path_for_user(payload.video_id, user_email)

    logger.info(
        "Uploading video=%s to %s (user=%s)",
        payload.video_id, payload.platform, user_email,
    )
    try:
        result = uploader.upload(
            tokens,
            video_path,
            title=payload.title,
            description=payload.description,
        )
    except UploadError as exc:
        logger.warning("Upload failed: %s", exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"status": "uploaded", **result}


def _resolve_uploader(platform: str):
    try:
        return get_uploader(platform)
    except UploadError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/subscribe")
def subscribe(user_email: str = Depends(current_user)) -> dict:
    try:
        checkout_url = create_checkout_session(user_email)
    except SubscriptionError as exc:
        logger.warning("Subscribe failed: %s", exc)
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"checkout_url": checkout_url}


@app.post("/stripe/webhook")
async def stripe_webhook(request: Request) -> dict:
    body = await request.body()
    signature = request.headers.get("stripe-signature", "")
    try:
        return handle_webhook(body, signature)
    except SubscriptionError as exc:
        logger.warning("Webhook rejected: %s", exc)
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/generate", status_code=202)
def generate(
    payload: GenerateRequest,
    user_email: str = Depends(current_user),
) -> dict:
    if not payload.auto and not payload.start_time:
        raise HTTPException(
            status_code=400,
            detail="start_time is required when auto=false",
        )
    if payload.language and payload.language not in SUPPORTED_LANGUAGES:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Unsupported language '{payload.language}'. "
                f"See GET /languages for the list."
            ),
        )

    logger.info(
        "/generate enqueue: email=%s auto=%s start=%s language=%s",
        user_email, payload.auto, payload.start_time, payload.language,
    )
    job_id = enqueue_job(user_email, payload.model_dump())
    return {"job_id": job_id, "status": "queued"}


@app.get("/jobs/{job_id}")
def get_job_status(
    job_id: str,
    user_email: str = Depends(current_user),
) -> dict:
    try:
        return get_job(job_id, user_email)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/jobs/{job_id}/stream")
async def stream_job_status(job_id: str, token: str = "") -> StreamingResponse:
    """Server-Sent Events stream of job status updates. EventSource can't send
    an Authorization header, so the JWT comes in as `?token=...`.
    """
    try:
        user_email = verify_token(token)
    except AuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    async def event_stream():
        last_payload: str | None = None
        while True:
            try:
                job = get_job(job_id, user_email)
            except JobNotFoundError:
                yield "event: error\ndata: not found\n\n"
                return
            payload = json.dumps(job)
            if payload != last_payload:
                yield f"event: status\ndata: {payload}\n\n"
                last_payload = payload
            if job["status"] in ("completed", "failed"):
                return
            await asyncio.sleep(1)

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.get("/jobs")
def get_job_list(user_email: str = Depends(current_user)) -> dict:
    return {"jobs": list_jobs(user_email)}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
