import asyncio
import json
import re
from typing import Any, Dict, List

import httpx
import config
import experience_memory

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", flags=re.IGNORECASE | re.MULTILINE)
_TRANSIENT_STATUS = {429, 500, 502, 503, 504}


def _extract_json_dict(raw_text: str) -> Dict[str, Any]:
    """Best-effort JSON dict parser for LLM responses with or without fences."""
    if not raw_text:
        return {}

    cleaned = _FENCE_RE.sub("", raw_text.strip()).strip()
    candidates = [cleaned]

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        candidates.append(cleaned[start : end + 1])

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            continue
    return {}


def _clamp_score(value: Any, default: int = 0) -> int:
    try:
        num = int(float(value))
    except (TypeError, ValueError):
        return default
    return max(0, min(100, num))


def _parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes", "y"}
    return False


def _parse_str_list(value: Any) -> List[str]:
    if isinstance(value, list):
        return [str(x).strip() for x in value if str(x).strip()][:5]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _safe_load_memory(limit: int = 8) -> str:
    try:
        return experience_memory.format_lessons_for_prompt(limit=limit)
    except Exception:
        return "No prior lessons logged yet."


def _safe_save_memory(payload: Dict[str, Any]) -> None:
    try:
        experience_memory.save_lesson(payload)
    except Exception:
        pass


async def score_narrative(ca: str, context_text: str) -> Dict[str, Any]:
    """Engine C: multi-persona analysis via FreeAI auto/chat:free with memory."""
    api_key = getattr(config, "FREEAI_API_KEY", "") or ""
    base_url = (getattr(config, "FREEAI_BASE_URL", "") or "https://www.freeai.com/api/v1").rstrip("/")

    default_fail = {
        "ca": ca,
        "model_used": "auto/chat:free",
        "narrative": "unknown",
        "velocity_score": 0,
        "is_cto": False,
        "dev_score": 0,
        "rugger_risk": 50,
        "whale_signal": 0,
        "influencer_heat": 0,
        "trader_score": 0,
        "rug_warnings": [],
        "experience_note": "",
        "raw_analysis": "",
    }

    if not api_key:
        return {**default_fail, "source": "no_api_key"}

    system_prompt = (
        "You are an expert crypto analyst evaluating a Solana token from ALL angles: "
        "Developer/Builder, Rugger, Whale, Influencer, and Trader. "
        "Return compact JSON ONLY with these exact keys: "
        "narrative (str), velocity_score (0-100 int), is_cto (bool), "
        "dev_score (0-100 int), rugger_risk (0-100 int, higher=more rug risk), "
        "whale_signal (0-100 int), influencer_heat (0-100 int), trader_score (0-100 int), "
        "rug_warnings (list of short str red flags), experience_note (1-sentence lesson/pattern)."
    )

    recent_memory = _safe_load_memory(limit=8)

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    body = {
        "model": "auto/chat:free",
        "max_tokens": 450,
        "messages": [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": (
                    f"Recent Experience Memory:\n{recent_memory}\n\n"
                    f"New Signal -> CA: {ca}\nSignal Context: {(context_text or '')[:1200]}"
                ),
            },
        ],
    }

    async with httpx.AsyncClient(timeout=25.0) as client:
        for attempt in range(3):
            r = await client.post(f"{base_url}/chat/completions", headers=headers, json=body)
            if r.status_code in _TRANSIENT_STATUS:
                if attempt < 2:
                    retry_after = float(r.headers.get("Retry-After", "2"))
                    await asyncio.sleep(min(max(retry_after, 1.5), 15.0))
                    continue
                return {
                    **default_fail,
                    "error": f"http_{r.status_code}",
                    "source": "freeai",
                }
            r.raise_for_status()

            try:
                data = r.json()
            except Exception:
                if attempt < 2:
                    await asyncio.sleep(1.5)
                    continue
                return {
                    **default_fail,
                    "error": "invalid_json_response",
                    "raw_analysis": (r.text or "")[:500],
                    "source": "freeai",
                }

            if not isinstance(data, dict):
                data = {}

            choices = data.get("choices") or []
            msg = (choices[0].get("message") if choices and isinstance(choices[0], dict) else None) or {}
            raw = str(msg.get("content") or "")
            parsed = _extract_json_dict(raw)

            model_used = str(data.get("model") or "auto/chat:free").strip() or "auto/chat:free"

            result = {
                "ca": ca,
                "model_used": model_used,
                "narrative": str(parsed.get("narrative") or "unknown").strip() or "unknown",
                "velocity_score": _clamp_score(parsed.get("velocity_score"), default=0),
                "is_cto": _parse_bool(parsed.get("is_cto", False)),
                "dev_score": _clamp_score(parsed.get("dev_score"), default=0),
                "rugger_risk": _clamp_score(parsed.get("rugger_risk"), default=50),
                "whale_signal": _clamp_score(parsed.get("whale_signal"), default=0),
                "influencer_heat": _clamp_score(parsed.get("influencer_heat"), default=0),
                "trader_score": _clamp_score(parsed.get("trader_score"), default=0),
                "rug_warnings": _parse_str_list(parsed.get("rug_warnings")),
                "experience_note": str(parsed.get("experience_note") or "").strip(),
                "raw_analysis": raw,
                "source": "freeai",
            }
            _safe_save_memory(result)
            return result

    return {**default_fail, "error": "rate_limited_429", "source": "freeai"}
    
