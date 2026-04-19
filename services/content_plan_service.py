import json
import logging
import os
import urllib.error
import urllib.request

logger = logging.getLogger(__name__)

DEFAULT_IDEA_COUNT = 30
MIN_IDEA_COUNT = 1
MAX_IDEA_COUNT = 50

OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
OPENAI_MODEL = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")

# Free local fallback (same provider we use for hooks).
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "llama3.2")
OLLAMA_TIMEOUT_SECONDS = int(os.environ.get("OLLAMA_TIMEOUT", "300"))

SYSTEM_PROMPT = (
    "You are a short-form video content strategist for TikTok, YouTube Shorts, "
    "and Instagram Reels. You produce concrete, high-retention ideas — never "
    "generic filler. Respond with valid JSON only."
)

USER_TEMPLATE = (
    "Generate {count} short-form video ideas for a '{niche}' channel.\n"
    "Each idea must include:\n"
    "- \"title\": under 70 chars, curiosity or outcome driven, no emoji\n"
    "- \"hook\": one-line scroll-stopping opener, under 12 words\n"
    "- \"description\": one short paragraph of what the video covers\n"
    "- \"hashtags\": 5-8 relevant hashtags, each starting with '#'\n\n"
    "Return JSON: "
    '{{"ideas": [{{"title": "...", "hook": "...", '
    '"description": "...", "hashtags": ["#..."]}}]}}'
)


class ContentPlanError(Exception):
    """Raised when the plan cannot be generated."""


def generate_content_plan(niche: str, count: int = DEFAULT_IDEA_COUNT) -> dict:
    niche = (niche or "").strip()
    if not niche:
        raise ContentPlanError("Niche is required")
    if not (MIN_IDEA_COUNT <= count <= MAX_IDEA_COUNT):
        raise ContentPlanError(
            f"count must be between {MIN_IDEA_COUNT} and {MAX_IDEA_COUNT}"
        )

    user_prompt = USER_TEMPLATE.format(count=count, niche=niche)
    raw: str | None = None

    if OPENAI_API_KEY:
        try:
            raw = _call_openai(user_prompt)
        except ContentPlanError as exc:
            logger.warning("OpenAI failed, falling back to Ollama: %s", exc)

    if raw is None:
        raw = _call_ollama(user_prompt)

    ideas = _parse_ideas(raw)
    logger.info("Generated %d ideas for niche=%s", len(ideas), niche)
    return {"niche": niche, "count": len(ideas), "ideas": ideas}


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------


def _call_openai(user_prompt: str) -> str:
    try:
        from openai import OpenAI, OpenAIError
    except ImportError as exc:
        raise ContentPlanError(
            "openai package is not installed; run `pip install openai`"
        ) from exc

    client = OpenAI()
    try:
        response = client.chat.completions.create(
            model=OPENAI_MODEL,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            response_format={"type": "json_object"},
            temperature=0.9,
            max_tokens=3000,
        )
    except OpenAIError as exc:
        raise ContentPlanError(f"OpenAI request failed: {exc}") from exc

    return response.choices[0].message.content or ""


def _call_ollama(user_prompt: str) -> str:
    payload = {
        "model": OLLAMA_MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "stream": False,
        "format": "json",
        "options": {"temperature": 0.9, "num_predict": 3000},
    }
    req = urllib.request.Request(
        f"{OLLAMA_URL}/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=OLLAMA_TIMEOUT_SECONDS) as resp:
            envelope = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ContentPlanError(
            "No LLM provider available. Set OPENAI_API_KEY or run Ollama "
            f"at {OLLAMA_URL}. ({exc})"
        ) from exc
    except json.JSONDecodeError as exc:
        raise ContentPlanError(f"Ollama returned non-JSON envelope: {exc}") from exc

    return (envelope.get("message") or {}).get("content") or ""


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def _normalize_hashtag(tag: str) -> str:
    tag = tag.strip().replace(" ", "")
    if not tag:
        return ""
    if not tag.startswith("#"):
        tag = "#" + tag.lstrip("#")
    return tag


def _parse_ideas(raw: str) -> list[dict]:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ContentPlanError(f"Model returned invalid JSON: {exc}") from exc

    ideas = data.get("ideas") if isinstance(data, dict) else None
    if not isinstance(ideas, list):
        raise ContentPlanError("Response missing 'ideas' array")

    cleaned: list[dict] = []
    for item in ideas:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title", "")).strip()
        if not title:
            continue

        raw_tags = item.get("hashtags") or []
        if not isinstance(raw_tags, list):
            raw_tags = []
        seen: set[str] = set()
        hashtags: list[str] = []
        for t in raw_tags:
            if not isinstance(t, str):
                continue
            normalized = _normalize_hashtag(t)
            key = normalized.lower()
            if normalized and key not in seen:
                seen.add(key)
                hashtags.append(normalized)

        cleaned.append(
            {
                "title": title,
                "hook": str(item.get("hook", "")).strip(),
                "description": str(item.get("description", "")).strip(),
                "hashtags": hashtags,
            }
        )

    if not cleaned:
        raise ContentPlanError("Model produced no usable ideas")
    return cleaned
