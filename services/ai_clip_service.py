import logging
import re
from dataclasses import dataclass
from typing import Iterable

from utils.time_utils import format_hhmmss

logger = logging.getLogger(__name__)

# Heuristic lexicon of "hook" words that tend to mark interesting moments.
# Kept small and readable on purpose — better to iterate than to chase a
# perfect list. Lowercase only; compared against lowercased tokens.
STRONG_WORDS: frozenset[str] = frozenset({
    # emotion / reaction
    "amazing", "incredible", "unbelievable", "insane", "crazy", "shocking",
    "wow", "oh", "god", "damn", "wait", "seriously", "literally",
    # superlatives / extremes
    "best", "worst", "huge", "massive", "biggest", "greatest", "ultimate",
    "never", "always", "every", "nothing", "everything", "nobody", "everyone",
    # stakes / danger
    "dangerous", "warning", "risk", "died", "death", "killed", "kill",
    "broken", "destroyed", "ruined", "disaster", "catastrophic",
    # curiosity / reveal
    "secret", "hidden", "truth", "lie", "revealed", "exposed", "mystery",
    "because", "why", "how", "what", "actually", "really",
    # money / outcomes
    "million", "billion", "rich", "broke", "free", "won", "lost", "win", "lose",
    # punchiness
    "love", "hate", "epic", "legendary", "must", "need", "first", "last",
})

WORD_PATTERN = re.compile(r"[A-Za-z']+")

CLIP_TARGET_SECONDS = 15
MIN_CLIP_SECONDS = 10
MAX_CLIP_SECONDS = 20
DEFAULT_TOP_N = 3

STRONG_WORD_WEIGHT = 2.0
QUESTION_WEIGHT = 3.0
EXCLAMATION_WEIGHT = 3.0


@dataclass
class Clip:
    start_time: str  # HH:MM:SS
    end_time: str    # HH:MM:SS
    score: float


def _score_text(text: str) -> float:
    tokens = [w.lower() for w in WORD_PATTERN.findall(text)]
    if not tokens:
        return 0.0
    strong_hits = sum(1 for t in tokens if t in STRONG_WORDS)
    questions = text.count("?")
    exclamations = text.count("!")
    score = (
        strong_hits * STRONG_WORD_WEIGHT
        + questions * QUESTION_WEIGHT
        + exclamations * EXCLAMATION_WEIGHT
    )
    # Normalize lightly by token count so longer rambles don't dominate.
    return score / max(1, len(tokens) / 10)


def _build_windows(
    segments: list[dict],
    target_seconds: int = CLIP_TARGET_SECONDS,
    min_seconds: int = MIN_CLIP_SECONDS,
    max_seconds: int = MAX_CLIP_SECONDS,
) -> list[tuple[float, float, str]]:
    """Group consecutive Whisper segments into windows roughly `target_seconds`
    long. Returns (start, end, joined_text) tuples."""
    windows: list[tuple[float, float, str]] = []
    current_segs: list[dict] = []
    current_start: float | None = None

    for seg in segments:
        seg_start = float(seg.get("start", 0.0))
        seg_end = float(seg.get("end", seg_start))
        if current_start is None:
            current_start = seg_start
        current_segs.append(seg)

        duration = seg_end - current_start
        if duration >= target_seconds:
            windows.append(
                (current_start, seg_end, " ".join(s.get("text", "") for s in current_segs))
            )
            current_segs = []
            current_start = None

    if current_segs and current_start is not None:
        end = float(current_segs[-1].get("end", current_start))
        if end - current_start >= min_seconds:
            windows.append(
                (current_start, end, " ".join(s.get("text", "") for s in current_segs))
            )

    # Clamp any accidental oversizing.
    return [
        (start, min(end, start + max_seconds), text)
        for (start, end, text) in windows
    ]


def _pick_non_overlapping(
    scored: Iterable[tuple[float, float, float]],
    top_n: int,
) -> list[tuple[float, float, float]]:
    """Greedy: take highest-scored first, skip any that overlap an existing pick."""
    chosen: list[tuple[float, float, float]] = []
    for start, end, score in sorted(scored, key=lambda x: x[2], reverse=True):
        if any(not (end <= c_start or start >= c_end) for c_start, c_end, _ in chosen):
            continue
        chosen.append((start, end, score))
        if len(chosen) >= top_n:
            break
    chosen.sort(key=lambda x: x[0])
    return chosen


def find_best_clips(transcript: dict, top_n: int = DEFAULT_TOP_N) -> list[Clip]:
    """Identify the `top_n` most interesting segments in a Whisper transcript.

    Scoring is heuristic: strong/emotional vocabulary + question/exclamation
    density. Windows are built from consecutive Whisper segments, ~15s each.
    """
    segments = transcript.get("segments") or []
    if not segments:
        logger.warning("Transcript has no segments; cannot detect clips")
        return []

    windows = _build_windows(segments)
    if not windows:
        logger.warning("No windows formed from transcript")
        return []

    scored = [(start, end, _score_text(text)) for start, end, text in windows]
    picked = _pick_non_overlapping(scored, top_n)

    clips = [
        Clip(
            start_time=format_hhmmss(int(start)),
            end_time=format_hhmmss(int(end)),
            score=round(score, 3),
        )
        for start, end, score in picked
    ]
    logger.info(
        "Selected %d clips from %d candidates (top score=%s)",
        len(clips), len(windows), clips[0].score if clips else "n/a",
    )
    return clips
