import logging
import os
import re
import uuid
from pathlib import Path
from typing import Any

from .ai_clip_service import STRONG_WORDS as _STRONG_WORDS

logger = logging.getLogger(__name__)

TEMP_DIR = Path("temp")
WHISPER_MODEL_NAME = "base"

# Highlight style: "uppercase" (default, universally compatible), "color"
# (wraps keywords in <font color="..."> — libass supports this in SRT),
# "both" (both transforms), or "none" (disable).
HIGHLIGHT_MODE = os.environ.get("SUBTITLE_HIGHLIGHT", "uppercase").lower()
HIGHLIGHT_COLOR = os.environ.get("SUBTITLE_HIGHLIGHT_COLOR", "#FFD500")

# Optional TikTok-style one-word-per-cue rendering. Requires Whisper to emit
# word-level timestamps, which adds a small amount of transcription time.
WORD_BY_WORD = os.environ.get("SUBTITLE_WORD_BY_WORD", "0") == "1"

WORD_PATTERN = re.compile(r"[A-Za-z][A-Za-z']*")

_model: Any | None = None


class SubtitleGenerationError(Exception):
    """Raised when subtitle generation fails."""


def _import_whisper():
    """Lazy import: lets the rest of the app boot even if whisper/torch aren't
    installed — callers that actually need transcription get a clean error."""
    try:
        import whisper  # noqa: WPS433 — intentional lazy import
        return whisper
    except ImportError as exc:
        raise SubtitleGenerationError(
            "openai-whisper is not installed. "
            "Install it (and system LLVM) to enable transcription."
        ) from exc


def _load_model():
    global _model
    if _model is None:
        whisper = _import_whisper()
        logger.info("Loading Whisper model: %s", WHISPER_MODEL_NAME)
        _model = whisper.load_model(WHISPER_MODEL_NAME)
    return _model


def extract_text_from_srt(srt_path: str) -> str:
    """Return plain text from an SRT file, dropping indices and timestamps."""
    try:
        content = Path(srt_path).read_text(encoding="utf-8", errors="ignore")
    except OSError as exc:
        logger.warning("Failed to read SRT %s: %s", srt_path, exc)
        return ""

    text_lines: list[str] = []
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.isdigit() or "-->" in stripped:
            continue
        # Strip any inline highlight tags we added.
        stripped = re.sub(r"</?font[^>]*>", "", stripped)
        text_lines.append(stripped)
    return " ".join(text_lines)


def transcribe_video(video_path: str) -> dict:
    """Run Whisper on the full video and return the raw transcript dict."""
    source = Path(video_path)
    if not source.is_file():
        raise SubtitleGenerationError(f"Input file does not exist: {video_path}")

    logger.info("Transcribing full video %s with Whisper", source.name)
    try:
        return _load_model().transcribe(str(source), verbose=False)
    except Exception as exc:
        logger.exception("Whisper transcription failed for %s", video_path)
        raise SubtitleGenerationError(f"Failed to transcribe video: {exc}") from exc


# ---------------------------------------------------------------------------
# Keyword highlighting
# ---------------------------------------------------------------------------


def _is_keyword(word: str, index: int) -> bool:
    """A token is a keyword if it's in the strong-word lexicon, or looks like
    a proper noun (capitalized mid-line, not already all-caps)."""
    lower = word.lower()
    if lower in _STRONG_WORDS:
        return True
    if (
        index > 0
        and len(word) > 1
        and word[0].isupper()
        and not word.isupper()
        and any(c.islower() for c in word[1:])
    ):
        return True
    return False


def _emphasize(word: str) -> str:
    if HIGHLIGHT_MODE == "none":
        return word
    out = word.upper() if HIGHLIGHT_MODE in ("uppercase", "both") else word
    if HIGHLIGHT_MODE in ("color", "both"):
        out = f'<font color="{HIGHLIGHT_COLOR}">{out}</font>'
    return out


def _highlight_line(text: str) -> str:
    tokens = list(WORD_PATTERN.finditer(text))
    if not tokens:
        return text

    result: list[str] = []
    cursor = 0
    for i, match in enumerate(tokens):
        word = match.group(0)
        result.append(text[cursor:match.start()])
        result.append(_emphasize(word) if _is_keyword(word, i) else word)
        cursor = match.end()
    result.append(text[cursor:])
    return "".join(result)


def _post_process_srt(srt_path: Path) -> None:
    """Rewrite the SRT in place with highlighted keywords. Timing untouched."""
    if HIGHLIGHT_MODE == "none":
        return
    try:
        original = srt_path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("Cannot re-read SRT for highlighting: %s", exc)
        return

    out_lines: list[str] = []
    for line in original.splitlines():
        if not line.strip() or line.strip().isdigit() or "-->" in line:
            out_lines.append(line)
            continue
        out_lines.append(_highlight_line(line))

    srt_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Word-by-word (TikTok style) SRT writer
# ---------------------------------------------------------------------------


def _format_srt_time(seconds: float) -> str:
    total_ms = max(0, int(round(seconds * 1000)))
    hours, remainder = divmod(total_ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def _write_srt_word_by_word(transcript: dict, output_path: Path) -> bool:
    """Write an SRT with one cue per word, using Whisper word-level timestamps.
    Returns True on success, False if word timestamps aren't available."""
    cues: list[str] = []
    index = 1
    for segment in transcript.get("segments") or []:
        words = segment.get("words") or []
        for w in words:
            text = (w.get("word") or "").strip()
            start = w.get("start")
            end = w.get("end")
            if not text or start is None or end is None or end <= start:
                continue

            tokens = list(WORD_PATTERN.finditer(text))
            displayed = (
                _emphasize(tokens[0].group(0))
                if tokens and _is_keyword(tokens[0].group(0), 1)
                else text
            )

            cues.append(str(index))
            cues.append(f"{_format_srt_time(start)} --> {_format_srt_time(end)}")
            cues.append(displayed)
            cues.append("")
            index += 1

    if index == 1:
        return False

    output_path.write_text("\n".join(cues) + "\n", encoding="utf-8")
    return True


# ---------------------------------------------------------------------------
# Public entrypoint
# ---------------------------------------------------------------------------


def generate_subtitles(video_path: str) -> str:
    source = Path(video_path)
    if not source.is_file():
        raise SubtitleGenerationError(f"Input file does not exist: {video_path}")

    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    stem = uuid.uuid4().hex
    output_path = TEMP_DIR / f"{stem}.srt"

    logger.info(
        "Transcribing %s (highlight=%s, word_by_word=%s)",
        source.name, HIGHLIGHT_MODE, WORD_BY_WORD,
    )
    try:
        model = _load_model()
        result = model.transcribe(
            str(source),
            verbose=False,
            word_timestamps=WORD_BY_WORD,
        )
    except Exception as exc:
        logger.exception("Whisper transcription failed for %s", video_path)
        raise SubtitleGenerationError(f"Failed to generate subtitles: {exc}") from exc

    wrote_word_mode = False
    if WORD_BY_WORD:
        wrote_word_mode = _write_srt_word_by_word(result, output_path)
        if not wrote_word_mode:
            logger.warning(
                "Word-level timestamps unavailable; falling back to segment SRT"
            )

    if not wrote_word_mode:
        try:
            from whisper.utils import get_writer
            writer = get_writer("srt", str(TEMP_DIR))
            writer(
                result,
                stem,
                {
                    "max_line_width": None,
                    "max_line_count": None,
                    "highlight_words": False,
                },
            )
        except Exception as exc:
            logger.exception("Failed to write SRT for %s", video_path)
            raise SubtitleGenerationError(f"Failed to write SRT: {exc}") from exc

        _post_process_srt(output_path)

    if not output_path.exists() or output_path.stat().st_size == 0:
        raise SubtitleGenerationError("Subtitle file was not produced")

    logger.info("Subtitles written to %s", output_path.name)
    return str(output_path.resolve())
