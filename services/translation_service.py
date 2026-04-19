import logging
import re
from pathlib import Path

from deep_translator import GoogleTranslator
from deep_translator.exceptions import BaseError as DeepTranslatorException

logger = logging.getLogger(__name__)

# Common languages exposed to the API. The underlying provider supports many
# more — this list is just what we advertise.
SUPPORTED_LANGUAGES: dict[str, str] = {
    "en": "English",
    "ru": "Russian",
    "hy": "Armenian",
    "es": "Spanish",
    "fr": "French",
    "de": "German",
    "it": "Italian",
    "pt": "Portuguese",
    "pl": "Polish",
    "tr": "Turkish",
    "ar": "Arabic",
    "ja": "Japanese",
    "ko": "Korean",
    "zh-CN": "Chinese (Simplified)",
}

_BLOCK_SPLIT = re.compile(r"\n\s*\n")


class TranslationError(Exception):
    """Raised when an SRT cannot be translated."""


def _parse_srt(content: str) -> list[dict]:
    blocks: list[dict] = []
    for raw in _BLOCK_SPLIT.split(content.strip()):
        lines = raw.strip().splitlines()
        if len(lines) < 2 or "-->" not in (lines[1] if len(lines) > 1 else ""):
            continue
        blocks.append(
            {
                "index": lines[0].strip(),
                "timestamp": lines[1].strip(),
                "text": "\n".join(lines[2:]).strip() if len(lines) > 2 else "",
            }
        )
    return blocks


def _assemble_srt(blocks: list[dict]) -> str:
    parts: list[str] = []
    for block in blocks:
        parts.append(block["index"])
        parts.append(block["timestamp"])
        parts.append(block["text"])
        parts.append("")
    return "\n".join(parts).rstrip() + "\n"


def translate_srt(
    srt_path: str,
    target_language: str,
    source_language: str = "auto",
) -> str:
    """Translate an SRT file into `target_language`. Returns the new file path.

    Timing and cue numbers are preserved exactly; only the text lines change.
    """
    if target_language not in SUPPORTED_LANGUAGES:
        raise TranslationError(
            f"Unsupported language '{target_language}'. "
            f"Supported: {', '.join(sorted(SUPPORTED_LANGUAGES))}"
        )

    source = Path(srt_path)
    if not source.is_file():
        raise TranslationError(f"SRT not found: {srt_path}")

    try:
        content = source.read_text(encoding="utf-8")
    except OSError as exc:
        raise TranslationError(f"Cannot read SRT {srt_path}: {exc}") from exc

    blocks = _parse_srt(content)
    if not blocks:
        raise TranslationError("SRT is empty or malformed")

    texts = [b["text"] for b in blocks]
    logger.info(
        "Translating %d cues to %s (%s)",
        len(texts), target_language, SUPPORTED_LANGUAGES[target_language],
    )

    try:
        translator = GoogleTranslator(source=source_language, target=target_language)
        translated = translator.translate_batch(texts)
    except DeepTranslatorException as exc:
        raise TranslationError(f"Translation provider failed: {exc}") from exc
    except Exception as exc:
        raise TranslationError(f"Unexpected translation error: {exc}") from exc

    if not translated or len(translated) != len(blocks):
        raise TranslationError("Translation returned mismatched cue count")

    for block, translated_text in zip(blocks, translated):
        block["text"] = (translated_text or block["text"]).strip() or block["text"]

    output_path = source.with_name(f"{source.stem}.{target_language}.srt")
    output_path.write_text(_assemble_srt(blocks), encoding="utf-8")
    return str(output_path.resolve())
