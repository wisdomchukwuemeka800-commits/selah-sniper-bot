import asyncio
import json
import re
from typing import Any, Dict

import httpx
import config

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", flags=re.IGNORECASE | re.MULTILINE)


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


def _clamp_score(value: Any) -> int:
    try:
        num = int(float(value))
    except (TypeError, ValueError):
        return 0
    return max(0, min(100, num))


def _parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes", "y"}
    return False


async def score_narrative(ca: str, context_text: str) -> Dict[str, Any]:
    """Engine C: calls FreeAI auto/chat:free with public text only (no secrets)."""
    api_key = getattr(config, "FREEAI_API_KEY", "") or ""
    base_url = (getattr(config, "FREEAI_BASE_URL", "") or "https://www.freeai.com/api/v1").rstrip("/")

    if not api_key:
        return {
            "ca": ca,
            "narrative": "unknown",
            "velocity_score": 0,
            "is_cto": False,
            "source": "no_api_key",
        }

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    body = {
        "model": "auto/chat:free",
        "messages": [
            {
                "role": "system",
                "content": (
                    "Return compact JSON only with keys: "
                    "narrative (str), velocity_score (0-100 int), is_cto (bool)."
                ),
            },
            {
                "role": "user",
                "content": f"CA: {ca}\nContext: {(context_text or '')[:1000]}",
            },
        ],
    }

    async with httpx.AsyncClient(timeout=25.0) as client:
        for attempt in range(3):
            r = await client.post(f"{base_url}/chat/completions", headers=headers, json=body)
            if r.status_code == 429:
                retry_after = float(r.headers.get("Retry-After", "2"))
                await asyncio.sleep(min(max(retry_after, 1.0), 15.0))
                continue
            r.raise_for_status()

            data = r.json()
            choices = data.get("choices") or []
            msg = (choices[0].get("message") if choices and isinstance(choices[0], dict) else None) or {}
            raw = str(msg.get("content") or "")
            parsed = _extract_json_dict(raw)

            narrative = str(parsed.get("narrative") or "unknown").strip() or "unknown"
            velocity_score = _clamp_score(parsed.get("velocity_score", 0))
            is_cto = _parse_bool(parsed.get("is_cto", False))

            return {
                "ca": ca,
                "model_used": data.get("model", "auto/chat:free"),
                "narrative": narrative,
                "velocity_score": velocity_score,
                "is_cto": is_cto,
                "raw_analysis": raw,
                "source": "freeai",
            }

    return {
        "ca": ca,
        "error": "rate_limited_429",
        "narrative": "unknown",
        "velocity_score": 0,
        "is_cto": False,
        "source": "freeai",
    }
    
