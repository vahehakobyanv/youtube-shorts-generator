import json
import logging
import os
import uuid
from concurrent.futures import ThreadPoolExecutor

from utils.db import get_connection

logger = logging.getLogger(__name__)

STATUS_QUEUED = "queued"
STATUS_PROCESSING = "processing"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"

DEFAULT_WORKERS = int(os.environ.get("JOB_WORKERS", "2"))

_executor: ThreadPoolExecutor | None = None


class JobNotFoundError(Exception):
    """Raised when a job ID doesn't exist or isn't owned by the caller."""


def _update(job_id: str, **fields) -> None:
    if not fields:
        return
    assignments = ", ".join(f"{k} = ?" for k in fields) + ", updated_at = CURRENT_TIMESTAMP"
    values = list(fields.values()) + [job_id]
    with get_connection() as conn:
        conn.execute(f"UPDATE jobs SET {assignments} WHERE id = ?", values)
        conn.commit()


def _run(job_id: str) -> None:
    """Worker function: picks up the job, runs the pipeline, writes status."""
    # Late imports break a circular dep chain (shorts_service → subtitle_service → ...).
    from .auth_service import record_video
    from .shorts_service import ShortsService
    from .subscription_service import PLAN_PRO, get_user_plan

    with get_connection() as conn:
        row = conn.execute(
            "SELECT email, request FROM jobs WHERE id = ?", (job_id,)
        ).fetchone()
    if not row:
        logger.warning("Job %s vanished before worker picked it up", job_id)
        return

    email, request_json = row
    try:
        request = json.loads(request_json)
    except json.JSONDecodeError as exc:
        _update(job_id, status=STATUS_FAILED, error=f"Corrupt request JSON: {exc}")
        return

    _update(job_id, status=STATUS_PROCESSING)
    logger.info("Job %s: processing (user=%s)", job_id, email)

    try:
        plan = get_user_plan(email)
        # Free plan always watermarks; Pro can opt out.
        effective_watermark = (
            request.get("watermark", True) if plan == PLAN_PRO else True
        )

        shorts = ShortsService()

        def _on_progress(stage: str) -> None:
            _update(job_id, progress=stage)

        common_kwargs = {
            "watermark": effective_watermark,
            "language": request.get("language"),
            "vertical_mode": request.get("vertical_mode") or "blur",
            "silence_trim": bool(request.get("silence_trim")),
            "on_progress": _on_progress,
        }
        if request.get("auto"):
            result = shorts.generate_auto(
                youtube_url=request["youtube_url"],
                **common_kwargs,
            )
        else:
            result = shorts.generate_clips(
                youtube_url=request["youtube_url"],
                start_time=request["start_time"],
                **common_kwargs,
            )

        for path in result.get("output_paths", []):
            record_video(email, path, request.get("youtube_url"))

        result["plan"] = plan
        _update(job_id, status=STATUS_COMPLETED, result=json.dumps(result))
        logger.info("Job %s: completed", job_id)
    except Exception as exc:
        logger.exception("Job %s failed", job_id)
        _update(job_id, status=STATUS_FAILED, error=str(exc))


def enqueue_job(user_email: str, request: dict) -> str:
    if _executor is None:
        raise RuntimeError("Job workers are not running. Call start_workers() first.")
    job_id = uuid.uuid4().hex
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO jobs (id, email, status, request) VALUES (?, ?, ?, ?)",
            (job_id, user_email.lower(), STATUS_QUEUED, json.dumps(request)),
        )
        conn.commit()
    _executor.submit(_run, job_id)
    logger.info("Job %s: queued (user=%s)", job_id, user_email)
    return job_id


def get_job(job_id: str, email: str) -> dict:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT id, status, progress, result, error, created_at, updated_at "
            "FROM jobs WHERE id = ? AND email = ?",
            (job_id, email.lower()),
        ).fetchone()
    if not row:
        raise JobNotFoundError(f"Job {job_id} not found")
    return {
        "id": row[0],
        "status": row[1],
        "progress": row[2],
        "result": json.loads(row[3]) if row[3] else None,
        "error": row[4],
        "created_at": row[5],
        "updated_at": row[6],
    }


def list_jobs(email: str, limit: int = 50) -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT id, status, progress, created_at, updated_at FROM jobs "
            "WHERE email = ? ORDER BY created_at DESC LIMIT ?",
            (email.lower(), limit),
        ).fetchall()
    return [
        {"id": r[0], "status": r[1], "progress": r[2],
         "created_at": r[3], "updated_at": r[4]}
        for r in rows
    ]


def start_workers(worker_count: int = DEFAULT_WORKERS) -> None:
    """Start the worker pool and requeue any jobs orphaned by a prior crash."""
    global _executor
    if _executor is not None:
        return
    _executor = ThreadPoolExecutor(
        max_workers=worker_count, thread_name_prefix="ysg-worker"
    )
    logger.info("Started %d job workers", worker_count)

    with get_connection() as conn:
        stale = conn.execute(
            "SELECT id FROM jobs WHERE status IN (?, ?)",
            (STATUS_QUEUED, STATUS_PROCESSING),
        ).fetchall()
    for (job_id,) in stale:
        logger.info("Requeuing stale job %s", job_id)
        _update(job_id, status=STATUS_QUEUED, error=None)
        _executor.submit(_run, job_id)


def shutdown_workers() -> None:
    global _executor
    if _executor is not None:
        logger.info("Shutting down job workers")
        _executor.shutdown(wait=False, cancel_futures=True)
        _executor = None
