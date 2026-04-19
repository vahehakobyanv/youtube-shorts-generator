import logging
from typing import Callable

from utils.cleanup import safe_unlink, safe_unlink_all
from utils.time_utils import format_hhmmss, parse_hhmmss

from .ai_clip_service import find_best_clips
from .face_service import detect_face_center
from .hook_service import HookGenerationError, generate_hooks
from .silence_service import SilenceTrimError, trim_silence
from .subtitle_service import (
    extract_text_from_srt,
    generate_subtitles,
    transcribe_video,
)
from .translation_service import TranslationError, translate_srt
from .video_service import (
    VideoProcessingError,
    _probe_duration,
    add_watermark,
    add_zoom_effect,
    burn_subtitles,
    convert_to_vertical,
    convert_to_vertical_crop,
    cut_video,
)
from .youtube_service import download_video

ProgressFn = Callable[[str], None]

VERTICAL_MODE_BLUR = "blur"       # original: blurred backdrop letterbox
VERTICAL_MODE_CROP = "crop_face"  # face-centered crop, no backdrop
VALID_VERTICAL_MODES = (VERTICAL_MODE_BLUR, VERTICAL_MODE_CROP)


def _report(fn: ProgressFn | None, message: str) -> None:
    if fn is None:
        return
    try:
        fn(message)
    except Exception:
        logger.exception("progress callback raised; ignoring")


def _prefix_progress(fn: ProgressFn | None, prefix: str) -> ProgressFn | None:
    if fn is None:
        return None
    return lambda msg: fn(f"{prefix}: {msg}")

logger = logging.getLogger(__name__)

DEFAULT_CLIP_COUNT = 3
DEFAULT_CLIP_SECONDS = 30


class ShortsService:
    def generate(
        self,
        youtube_url: str,
        start_time: str,
        end_time: str,
        watermark: bool = True,
        language: str | None = None,
    ) -> dict:
        """Produce a single clip for the given time range."""
        source_path: str | None = None
        try:
            source_path = download_video(youtube_url)
            clip = self._build_clip(
                source_path, start_time, end_time, watermark, language
            )
            return {
                "status": "completed",
                "output_path": clip["output_path"],
                "input": {
                    "youtube_url": youtube_url,
                    "start_time": start_time,
                    "end_time": end_time,
                    "watermark": watermark,
                },
            }
        finally:
            safe_unlink(source_path)

    def generate_clips(
        self,
        youtube_url: str,
        start_time: str,
        clip_count: int = DEFAULT_CLIP_COUNT,
        clip_seconds: int = DEFAULT_CLIP_SECONDS,
        watermark: bool = True,
        language: str | None = None,
        vertical_mode: str = VERTICAL_MODE_BLUR,
        silence_trim: bool = False,
        on_progress: ProgressFn | None = None,
    ) -> dict:
        """Produce `clip_count` consecutive clips of `clip_seconds` length each,
        starting at `start_time`. Intermediates are deleted; only finals remain."""
        start_seconds = parse_hhmmss(start_time)

        logger.info(
            "Generating %d clips of %ds starting at %s (watermark=%s) from %s",
            clip_count, clip_seconds, start_time, watermark, youtube_url,
        )

        source_path: str | None = None
        final_paths: list[str] = []
        clips_meta: list[dict] = []
        try:
            _report(on_progress, "downloading")
            source_path = download_video(youtube_url)

            # Clamp clip_count to what the source can actually supply so we
            # don't fail mid-way through with an opaque ffmpeg stream error.
            duration = _probe_duration(source_path)
            max_fits = max(0, int((duration - start_seconds) // clip_seconds))
            if max_fits == 0:
                raise VideoProcessingError(
                    f"Source is only {duration:.1f}s long; no {clip_seconds}s clip "
                    f"fits starting at {start_time}."
                )
            if max_fits < clip_count:
                logger.info(
                    "Source duration %.1fs fits %d clip(s); requested %d → clamping.",
                    duration, max_fits, clip_count,
                )
                clip_count = max_fits

            for index in range(clip_count):
                clip_start = start_seconds + index * clip_seconds
                clip_end = clip_start + clip_seconds
                logger.info(
                    "Building clip %d/%d (%s -> %s)",
                    index + 1, clip_count,
                    format_hhmmss(clip_start), format_hhmmss(clip_end),
                )
                clip = self._build_clip(
                    source_path,
                    format_hhmmss(clip_start),
                    format_hhmmss(clip_end),
                    watermark,
                    language,
                    vertical_mode=vertical_mode,
                    silence_trim=silence_trim,
                    on_progress=_prefix_progress(on_progress, f"clip {index + 1}/{clip_count}"),
                )
                final_paths.append(clip["output_path"])
                clips_meta.append({"index": index, **clip})

            logger.info("Generated %d clips", len(final_paths))
            _report(on_progress, "done")
            return {
                "status": "completed",
                "clips": clips_meta,
                "output_paths": final_paths,
                "input": {
                    "youtube_url": youtube_url,
                    "start_time": start_time,
                    "clip_count": clip_count,
                    "clip_seconds": clip_seconds,
                    "watermark": watermark,
                    "language": language,
                    "vertical_mode": vertical_mode,
                    "silence_trim": silence_trim,
                },
            }
        except Exception:
            # On failure, discard any partial finals so callers never see half a job.
            safe_unlink_all(final_paths)
            raise
        finally:
            safe_unlink(source_path)

    def generate_auto(
        self,
        youtube_url: str,
        watermark: bool = True,
        language: str | None = None,
        vertical_mode: str = VERTICAL_MODE_BLUR,
        silence_trim: bool = False,
        on_progress: ProgressFn | None = None,
    ) -> dict:
        """Automatically pick the most interesting moments and build clips from
        them. Transcribes the full video once for AI-based clip detection."""
        logger.info("Generating AI-picked clips (watermark=%s) from %s", watermark, youtube_url)

        source_path: str | None = None
        final_paths: list[str] = []
        clips_meta: list[dict] = []
        try:
            _report(on_progress, "downloading")
            source_path = download_video(youtube_url)
            _report(on_progress, "transcribing full video for AI clip detection")
            transcript = transcribe_video(source_path)
            picks = find_best_clips(transcript)
            if not picks:
                raise ValueError("AI could not identify any clip candidates in this video")

            logger.info("AI picked %d clips", len(picks))
            for index, pick in enumerate(picks):
                logger.info(
                    "Building AI clip %d/%d (%s -> %s, score=%.2f)",
                    index + 1, len(picks), pick.start_time, pick.end_time, pick.score,
                )
                built = self._build_clip(
                    source_path, pick.start_time, pick.end_time, watermark, language,
                    vertical_mode=vertical_mode,
                    silence_trim=silence_trim,
                    on_progress=_prefix_progress(on_progress, f"clip {index + 1}/{len(picks)}"),
                )
                final_paths.append(built["output_path"])
                clips_meta.append({"index": index, "score": pick.score, **built})

            _report(on_progress, "done")
            return {
                "status": "completed",
                "mode": "auto",
                "clips": clips_meta,
                "output_paths": final_paths,
                "input": {
                    "youtube_url": youtube_url,
                    "watermark": watermark,
                    "language": language,
                    "vertical_mode": vertical_mode,
                    "silence_trim": silence_trim,
                },
            }
        except Exception:
            safe_unlink_all(final_paths)
            raise
        finally:
            safe_unlink(source_path)

    @staticmethod
    def _build_clip(
        source_path: str,
        start_time: str,
        end_time: str,
        watermark: bool,
        language: str | None = None,
        vertical_mode: str = VERTICAL_MODE_BLUR,
        silence_trim: bool = False,
        on_progress: ProgressFn | None = None,
    ) -> dict:
        """Produce one final clip. Deletes intermediates on both success and failure."""
        clip_path: str | None = None
        trimmed_path: str | None = None
        vertical_path: str | None = None
        zoomed_path: str | None = None
        subtitle_path: str | None = None
        translated_srt: str | None = None
        burned_path: str | None = None
        try:
            _report(on_progress, "cutting")
            clip_path = cut_video(source_path, start_time, end_time)

            working = clip_path
            if silence_trim:
                _report(on_progress, "trimming silence")
                try:
                    trimmed_path = trim_silence(clip_path)
                    working = trimmed_path
                except SilenceTrimError as exc:
                    logger.warning("Silence trim skipped: %s", exc)
                    trimmed_path = None

            _report(on_progress, "formatting vertical")
            if vertical_mode == VERTICAL_MODE_CROP:
                face_center = detect_face_center(working)
                vertical_path = convert_to_vertical_crop(working, face_center)
            else:
                vertical_path = convert_to_vertical(working)

            _report(on_progress, "zooming")
            zoomed_path = add_zoom_effect(vertical_path)

            _report(on_progress, "transcribing")
            subtitle_path = generate_subtitles(zoomed_path)

            transcript_text = extract_text_from_srt(subtitle_path)
            _report(on_progress, "generating hooks")
            hooks = ShortsService._safe_generate_hooks(transcript_text)

            burn_srt = subtitle_path
            if language:
                _report(on_progress, f"translating → {language}")
                translated_srt = translate_srt(subtitle_path, language)
                burn_srt = translated_srt

            _report(on_progress, "burning subtitles")
            burned_path = burn_subtitles(zoomed_path, burn_srt)

            if watermark:
                _report(on_progress, "adding watermark")
                final_path = add_watermark(burned_path)
            else:
                final_path = burned_path
                burned_path = None  # keep it — it's the final

            return {
                "start_time": start_time,
                "end_time": end_time,
                "output_path": final_path,
                "hooks": hooks,
                "language": language,
            }
        finally:
            safe_unlink_all(
                [clip_path, trimmed_path, vertical_path, zoomed_path,
                 subtitle_path, translated_srt, burned_path]
            )

    @staticmethod
    def _safe_generate_hooks(text: str) -> list[str]:
        """Hook generation is best-effort — a missing API key or API outage must
        not fail the whole pipeline. Return [] and log on failure."""
        if not text.strip():
            return []
        try:
            return generate_hooks(text)
        except HookGenerationError as exc:
            logger.warning("Hook generation skipped: %s", exc)
            return []
