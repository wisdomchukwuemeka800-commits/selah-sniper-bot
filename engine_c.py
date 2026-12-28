import asyncio
from typing import Any, Dict
import httpx
import config


async def score_narrative(ca: str, context_text: str) -> Dict[str, Any]:
    """Engine C: calls FreeAI auto/chat:free with public text only (no secrets)."""
    if not config.FREEAI_API_KEY:
        return {"ca": ca, "narrative": "unknown", "velocity_score": 0, "source": "no_api_key"}

    headers = {
        "Authorization": f"Bearer {config.FREEAI_API_KEY}",
        "Content-Type": "application/json",
    }
    body = {
        "model": "auto/chat:free",
        "messages": [
            {
                "role": "system",
                "content": "Return compact JSON with keys: narrative (str), velocity_score (0-100 int), is_cto (bool).",
            },
            {"role": "user", "content": f"CA: {ca}\nContext: {context_text[:1000]}"},
        ],
    }

    async with httpx.AsyncClient(timeout=25.0) as client:
        for attempt in range(3):
            r = await client.post(f"{config.FREEAI_BASE_URL}/chat/completions", headers=headers, json=body)
            if r.status_code == 429:
                retry_after = float(r.headers.get("Retry-After", "2"))
                await asyncio.sleep(min(max(retry_after, 1.0), 15.0))
                continue
            r.raise_for_status()
            data = r.json()
            msg = ((data.get("choices") or [{}])[0]).get("message") or {}
            return {
                "ca": ca,
                "model_used": data.get("model", "auto/chat:free"),
                "raw_analysis": msg.get("content", ""),
                "source": "freeai",
            }

    return {"ca": ca, "error": "rate_limited_429", "source": "freeai"}
  
