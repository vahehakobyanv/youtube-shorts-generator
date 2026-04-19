import logging
import re
import shutil
import subprocess
from pathlib import Path

from .video_service import (
    TEMP_DIR,
    FFMPEG_TIMEOUT_SECONDS,
    VideoProcessingError,
    _ensure_ffmpeg,
    _prepare_path,
    _probe_duration,
    _run_ffmpeg,
)

logger = logging.getLogger(__name__)

# Pauses longer than this (seconds) get cut out.
DEFAULT_MIN_SILENCE = 0.5
# Noise floor for silence detection (dB). Lower = stricter (more cuts).
DEFAULT_NOISE_DB = -30
# Small safety pad kept around each speech segment to avoid chopping attacks.
KEEP_PAD_SECONDS = 0.08
# Ignore keep-segments shorter than this (likely detector noise).
MIN_KEEP_SECONDS = 0.25

_SILENCE_RE = re.compile(
    r"silence_(?P<kind>start|end):\s*(?P<t>-?[\d.]+)"
)


class SilenceTrimError(VideoProcessingError):
    """Raised when silence trimming fails."""


def _detect_silences(
    video_path: str, noise_db: float, min_duration: float
) -> list[tuple[float, float]]:
    ffmpeg = _ensure_ffmpeg()
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-i", video_path,
        "-af", f"silencedetect=noise={noise_db}dB:d={min_duration}",
        "-f", "null",
        "-",
    ]
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=FFMPEG_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise SilenceTrimError("ffmpeg silencedetect timed out") from exc

    silences: list[tuple[float, float]] = []
    pending_start: float | None = None
    for line in result.stderr.splitlines():
        m = _SILENCE_RE.search(line)
        if not m:
            continue
        t = float(m.group("t"))
        if m.group("kind") == "start":
            pending_start = t
        elif m.group("kind") == "end" and pending_start is not None:
            silences.append((max(0.0, pending_start), t))
            pending_start = None
    return silences


def _invert(silences: list[tuple[float, float]], total: float) -> list[tuple[float, float]]:
    """Return the keep-segments — the gaps *between* silences."""
    keeps: list[tuple[float, float]] = []
    cursor = 0.0
    for s_start, s_end in sorted(silences):
        if s_start > cursor + KEEP_PAD_SECONDS:
            keeps.append((max(0.0, cursor - KEEP_PAD_SECONDS), s_start + KEEP_PAD_SECONDS))
        cursor = s_end
    if total - cursor > KEEP_PAD_SECONDS:
        keeps.append((max(0.0, cursor - KEEP_PAD_SECONDS), total))
    return [(s, e) for s, e in keeps if e - s >= MIN_KEEP_SECONDS]


def trim_silence(
    video_path: str,
    min_silence: float = DEFAULT_MIN_SILENCE,
    noise_db: float = DEFAULT_NOISE_DB,
) -> str:
    """Cut out long silent gaps from a video, concatenating the speech chunks.

    Returns path to the trimmed video, or the original path if nothing to trim.
    """
    source = Path(video_path)
    if not source.is_file():
        raise SilenceTrimError(f"Input file does not exist: {video_path}")

    duration = _probe_duration(str(source))
    silences = _detect_silences(str(source), noise_db, min_silence)
    keeps = _invert(silences, duration)

    total_kept = sum(e - s for s, e in keeps)
    logger.info(
        "Silence-trim: %d silence(s), %d keep segments, %.1fs → %.1fs",
        len(silences), len(keeps), duration, total_kept,
    )

    # Nothing to cut or detector found nothing useful → no-op.
    if len(keeps) <= 1 and (not silences or total_kept >= duration - 0.1):
        return str(source.resolve())

    if not keeps or total_kept < 1.0:
        raise SilenceTrimError(
            "Silence detection would remove (almost) everything; aborting."
        )

    ffmpeg = _ensure_ffmpeg()
    output_path = _prepare_path(TEMP_DIR)

    parts: list[str] = []
    for i, (s, e) in enumerate(keeps):
        parts.append(
            f"[0:v]trim=start={s:.3f}:end={e:.3f},setpts=PTS-STARTPTS[v{i}]"
        )
        parts.append(
            f"[0:a]atrim=start={s:.3f}:end={e:.3f},asetpts=PTS-STARTPTS[a{i}]"
        )
    streams = "".join(f"[v{i}][a{i}]" for i in range(len(keeps)))
    parts.append(f"{streams}concat=n={len(keeps)}:v=1:a=1[outv][outa]")

    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel", "error",
        "-nostdin",
        "-y",
        "-i", str(source),
        "-filter_complex", ";".join(parts),
        "-map", "[outv]",
        "-map", "[outa]",
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", "20",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", "128k",
        "-movflags", "+faststart",
        str(output_path),
    ]

    _run_ffmpeg(cmd, output_path, step="silence-trim")
    return str(output_path.resolve())
