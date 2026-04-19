import json
import logging
import os
import random
import re
import urllib.error
import urllib.request
from collections import Counter

logger = logging.getLogger(__name__)

HOOK_COUNT = 3
MAX_INPUT_CHARS = 3000

# --- Local LLM provider (Ollama) ----------------------------------------------
# Ollama is free, runs locally, no signup. Install:
#   brew install ollama && ollama serve &
#   ollama pull llama3.2
# Then hook quality upgrades automatically; no code change needed.

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "llama3.2")
OLLAMA_TIMEOUT_SECONDS = 20

# "auto" → try Ollama, fall back to rules. "rules" → skip Ollama entirely.
HOOK_PROVIDER = os.environ.get("HOOK_PROVIDER", "auto").lower()

LLM_SYSTEM = (
    "You write viral short-form video hooks for TikTok and Reels. "
    "Respond with valid JSON only — no prose, no markdown."
)

LLM_USER_TEMPLATE = (
    "Write exactly 3 one-line hooks for this clip.\n"
    "Each hook must be:\n"
    "- under 10 words\n"
    "- curiosity-driving, present tense, punchy\n"
    "- no hashtags, no emoji, no surrounding quotes\n\n"
    'Return JSON of the form: {{"hooks": ["...", "...", "..."]}}\n\n'
    "Transcript:\n{text}"
)

# --- Rule-based fallback ------------------------------------------------------

GENERIC_HOOKS: tuple[str, ...] = (
    "You won't believe what happens next",
    "This changed everything",
    "Nobody talks about this",
    "Wait until you see this",
    "The truth nobody tells you",
    "What they don't want you to know",
    "This will blow your mind",
    "You need to see this",
    "Stop scrolling and watch this",
    "This is why everyone's wrong",
    "I can't believe this is real",
    "This should be illegal",
    "Watch this before it gets deleted",
)

TOPIC_HOOKS: tuple[str, ...] = (
    "You won't believe what {subject} can do",
    "The truth about {subject}",
    "Nobody talks about {subject} like this",
    "Here's what {subject} really means",
    "Why {subject} changes everything",
    "{subject} will blow your mind",
    "What they don't tell you about {subject}",
    "The real reason behind {subject}",
)

STOPWORDS: frozenset[str] = frozenset({
    "the", "and", "that", "this", "with", "from", "they", "them", "their",
    "have", "has", "had", "will", "would", "could", "should", "about",
    "into", "just", "like", "been", "were", "what", "when", "where",
    "which", "while", "there", "here", "then", "than", "because", "some",
    "such", "also", "very", "much", "many", "more", "most", "only",
    "other", "over", "back", "again", "really", "actually", "literally",
    "something", "someone", "anyone", "everyone", "nothing", "everything",
    "your", "yours", "mine", "ours", "his", "her", "him", "she", "you",
    "its", "it's", "i'm", "don't", "can't", "won't", "didn't", "isn't",
    "gonna", "wanna", "yeah", "yes", "okay", "well", "now", "get", "got",
    "going", "make", "made", "take", "took", "come", "came", "see", "saw",
    "know", "knew", "think", "thought", "say", "said", "tell", "told",
    "want", "wanted", "need", "needed", "look", "looking", "thing",
    "things", "people", "person", "time", "times", "way", "ways",
})

WORD_PATTERN = re.compile(r"[A-Za-z][A-Za-z']+")


class HookGenerationError(Exception):
    """Raised when hook generation fails."""


def _extract_subject(text: str) -> str | None:
    tokens = [w.lower() for w in WORD_PATTERN.findall(text)]
    candidates = [t for t in tokens if len(t) > 3 and t not in STOPWORDS]
    if not candidates:
        return None
    counts = Counter(candidates)
    return counts.most_common(1)[0][0]


def _clean_hook(raw: str) -> str:
    return raw.strip().strip('"').strip("'").rstrip(".")


def _rule_based_hooks(text: str) -> list[str]:
    subject = _extract_subject(text)
    rng = random.Random(hash(text) & 0xFFFFFFFF)

    pool: list[str] = []
    if subject:
        pool.extend(t.format(subject=subject) for t in TOPIC_HOOKS)
    pool.extend(GENERIC_HOOKS)

    rng.shuffle(pool)
    hooks: list[str] = []
    seen: set[str] = set()
    for candidate in pool:
        key = candidate.lower()
        if key in seen:
            continue
        seen.add(key)
        hooks.append(candidate)
        if len(hooks) >= HOOK_COUNT:
            break
    return hooks


def _ollama_hooks(text: str) -> list[str]:
    """Call a local Ollama instance. Raises on any failure so the caller can
    fall back to the rule-based generator."""
    payload = {
        "model": OLLAMA_MODEL,
        "messages": [
            {"role": "system", "content": LLM_SYSTEM},
            {"role": "user", "content": LLM_USER_TEMPLATE.format(text=text)},
        ],
        "stream": False,
        "format": "json",
        "options": {"temperature": 0.9, "num_predict": 200},
    }
    req = urllib.request.Request(
        f"{OLLAMA_URL}/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=OLLAMA_TIMEOUT_SECONDS) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError) as exc:
        raise HookGenerationError(f"Ollama unavailable at {OLLAMA_URL}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise HookGenerationError(f"Ollama returned non-JSON envelope: {exc}") from exc

    content = (body.get("message") or {}).get("content") or ""
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as exc:
        raise HookGenerationError(f"Ollama content is not JSON: {exc}") from exc

    raw_hooks = parsed.get("hooks") if isinstance(parsed, dict) else None
    if not isinstance(raw_hooks, list):
        raise HookGenerationError("Ollama response missing 'hooks' list")

    hooks = [_clean_hook(h) for h in raw_hooks if isinstance(h, str) and h.strip()]
    if len(hooks) < HOOK_COUNT:
        raise HookGenerationError(f"Ollama returned only {len(hooks)} hooks")
    return hooks[:HOOK_COUNT]


def generate_hooks(text: str) -> list[str]:
    """Generate `HOOK_COUNT` viral one-line hooks for a clip transcript.

    Tries a local Ollama LLM first (free, high quality). If Ollama is not
    running or fails, falls back to a rule-based template generator so the
    pipeline always produces hooks.
    """
    if not text or not text.strip():
        raise HookGenerationError("Transcript text is empty")

    trimmed = text.strip()[:MAX_INPUT_CHARS]

    if HOOK_PROVIDER in ("auto", "ollama"):
        try:
            hooks = _ollama_hooks(trimmed)
            logger.info("Hooks (Ollama/%s): %s", OLLAMA_MODEL, hooks)
            return hooks
        except HookGenerationError as exc:
            if HOOK_PROVIDER == "ollama":
                raise
            logger.info("Ollama unavailable, falling back to rules: %s", exc)

    hooks = _rule_based_hooks(trimmed)
    if not hooks:
        raise HookGenerationError("Could not produce any hooks")
    logger.info("Hooks (rules): %s", hooks)
    return hooks
