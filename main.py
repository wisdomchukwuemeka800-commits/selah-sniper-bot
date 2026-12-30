import asyncio
import json
import os
import re
import time
from collections import deque
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from fastapi import FastAPI
from pydantic import BaseModel
from telethon import TelegramClient, events
from telethon.sessions import StringSession
import uvicorn

BASE_DIR = Path(__file__).resolve().parent
MEMORY_PATH = BASE_DIR / "experience_memory.json"

SOL_CA_RE = re.compile(
    r"(?<![1-9A-HJ-NP-Za-km-z])[1-9A-HJ-NP-Za-km-z]{32,44}(?![1-9A-HJ-NP-Za-km-z])"
)
SYS_PROGS = {
    "11111111111111111111111111111111",
    "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
    "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
    "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL",
}
FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", flags=re.I | re.M)
TRANSIENT_STATUS = {429, 500, 502, 503, 504}


def _load_local_env() -> None:
    try:
        from dotenv import load_dotenv  # type: ignore

        load_dotenv(BASE_DIR / ".env")
        load_dotenv()
    except ImportError:
        pass

    candidates = [BASE_DIR / ".env", Path.cwd() / ".env"]
    seen = set()
    for env_path in candidates:
        resolved = str(env_path.resolve())
        if resolved in seen or not env_path.exists():
            continue
        seen.add(resolved)
        try:
            lines = env_path.read_text(encoding="utf-8").splitlines()
        except Exception:
            continue
        for raw_line in lines:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


_load_local_env()


def _env(k: str, d: str = "", req: bool = False) -> str:
    v = os.getenv(k, d).strip()
    if req and not v:
        raise RuntimeError(f"Missing env: {k}")
    return v


def _env_int(k: str, d: int, req: bool = False) -> int:
    raw = _env(k, str(d), req=req)
    try:
        return int(raw)
    except ValueError:
        if req:
            raise RuntimeError(f"Invalid integer env: {k}")
        return d


def _env_float(k: str, d: float) -> float:
    raw = _env(k, str(d), req=False)
    try:
        return float(raw)
    except ValueError:
        return d


class Config:
    TG_API_ID: int = _env_int("TG_API_ID", 0, req=True)
    TG_API_HASH: str = _env("TG_API_HASH", req=True)
    TG_SESSION_STRING: str = _env("TG_SESSION_STRING", req=True)
    TRENDING_CHAT: str = _env("TRENDING_CHAT", req=True)
    FREEAI_API_KEY: str = _env("FREEAI_API_KEY", req=True)

    FREEAI_BASE_URL: str = (
        _env("FREEAI_BASE_URL", "https://www.freeai.com/api/v1").rstrip("/")
        or "https://www.freeai.com/api/v1"
    )
    ENGINE_B_URL: str = _env("ENGINE_B_URL", "").rstrip("/")
    PORT: int = _env_int("PORT", 33385, req=False)
    SYSTEM_NAME: str = _env("SYSTEM_NAME", "Selah Sniper Bot") or "Selah Sniper Bot"
    MIN_LIQUIDITY_USD: float = _env_float("MIN_LIQUIDITY_USD", 5000.0)
    MIN_VOL_H1_USD: float = _env_float("MIN_VOL_H1_USD", 0.0)

    SUPABASE_URL: str = _env("SUPABASE_URL", "").rstrip("/")
    SUPABASE_KEY: str = _env("SUPABASE_KEY", "")
    SUPABASE_TABLE: str = _env("SUPABASE_TABLE", "experience_memory") or "experience_memory"


def _clamp(v: Any, d: int = 0) -> int:
    try:
        return max(0, min(100, int(float(v))))
    except Exception:
        return d


def _bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    return str(v).strip().lower() in {"true", "1", "yes", "y"}


def _strs(v: Any) -> List[str]:
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()][:5]
    return [str(v).strip()] if isinstance(v, str) and v.strip() else []


def load_lessons() -> List[Dict[str, Any]]:
    if not MEMORY_PATH.exists():
        return []
    try:
        data = json.loads(MEMORY_PATH.read_text(encoding="utf-8"))
        return data[-60:] if isinstance(data, list) else []
    except Exception:
        return []


def format_lessons(limit: int = 8) -> str:
    rows = load_lessons()[-limit:]
    if not rows:
        return "No prior lessons logged yet."
    return "\n".join(
        f"- {str(r.get('ca', ''))[:8]} ({r.get('narrative', 'unknown')}, "
        f"rug={r.get('rugger_risk', 50)}): {r.get('experience_note', '')}"
        for r in rows
    )


async def _sync_supabase(row: Dict[str, Any]) -> None:
    if not Config.SUPABASE_URL or not Config.SUPABASE_KEY:
        return
    headers = {
        "apikey": Config.SUPABASE_KEY,
        "Authorization": f"Bearer {Config.SUPABASE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "resolution=merge-duplicates",
    }
    try:
        async with httpx.AsyncClient(timeout=8.0) as c:
            await c.post(
                f"{Config.SUPABASE_URL}/rest/v1/{Config.SUPABASE_TABLE}",
                headers=headers,
                json=row,
            )
    except Exception:
        pass


async def save_lesson(res: Dict[str, Any]) -> None:
    if res.get("source") != "freeai":
        return
    note = str(res.get("experience_note") or "").strip()
    warns = res.get("rug_warnings") or []
    if not note and not warns:
        return
    row = {
        "ts": int(time.time()),
        "ca": res.get("ca", ""),
        "narrative": res.get("narrative", "unknown"),
        "velocity_score": res.get("velocity_score", 0),
        "dev_score": res.get("dev_score", 0),
        "rugger_risk": res.get("rugger_risk", 50),
        "whale_signal": res.get("whale_signal", 0),
        "rug_warnings": warns[:5],
        "experience_note": note[:220],
    }
    lessons = (load_lessons() + [row])[-60:]
    tmp = MEMORY_PATH.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(lessons, indent=2), encoding="utf-8")
        os.replace(tmp, MEMORY_PATH)
    except Exception:
        pass
    await _sync_supabase(row)


app = FastAPI(title=f"{Config.SYSTEM_NAME} - Engine B")
STATE: Dict[str, Any] = {
    "started_at": int(time.time()),
    "engineA_tracked": 0,
    "validated_tokens": {},
    "last_ingest_at": None,
}


class TrendingPayload(BaseModel):
    chat: str
    text: str
    message_id: Optional[int] = None


@app.get("/health")
def health():
    return {
        "status": "ok",
        "system": Config.SYSTEM_NAME,
        "tracked": STATE["engineA_tracked"],
        "validated": len(STATE["validated_tokens"]),
    }


async def process_trending(payload: TrendingPayload) -> Dict[str, Any]:
    STATE["engineA_tracked"] += 1
    STATE["last_ingest_at"] = int(time.time())
    cas = [
        c
        for c in dict.fromkeys(SOL_CA_RE.findall(payload.text or ""))
        if c not in SYS_PROGS
    ]
    results = []
    async with httpx.AsyncClient(timeout=10.0) as client:
        for ca in cas:
            pair = None
            try:
                r = await client.get(f"https://api.dexscreener.com/latest/dex/tokens/{ca}")
                if r.status_code == 200:
                    data = r.json()
                    pairs = [
                        p
                        for p in (data.get("pairs") or [])
                        if isinstance(p, dict) and p.get("chainId") == "solana"
                    ]
                    pairs.sort(
                        key=lambda p: float(((p.get("liquidity") or {}).get("usd")) or 0.0),
                        reverse=True,
                    )
                    pair = pairs[0] if pairs else None
            except Exception:
                pass
            liq = float((((pair or {}).get("liquidity") or {}).get("usd")) or 0.0)
            vol = float((((pair or {}).get("volume") or {}).get("h1")) or 0.0)
            rec = {
                "ca": ca,
                "dex": (pair or {}).get("dexId", "unknown"),
                "liquidity_usd": liq,
                "volume_h1_usd": vol,
                "passed_b": liq >= Config.MIN_LIQUIDITY_USD and vol >= Config.MIN_VOL_H1_USD,
                "updated_at": int(time.time()),
            }
            STATE["validated_tokens"][ca] = rec
            results.append(rec)

    if len(STATE["validated_tokens"]) > 2000:
        for k in list(STATE["validated_tokens"].keys())[:-1000]:
            STATE["validated_tokens"].pop(k, None)

    return {
        "tracked": True,
        "ca": results[0]["ca"] if results else None,
        "passed_b": any(x["passed_b"] for x in results),
        "results": results,
    }


@app.post("/ingest/trending")
async def ingest_trending(payload: TrendingPayload):
    return await process_trending(payload)


async def score_narrative(ca: str, text: str) -> Dict[str, Any]:
    fail = {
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
        "source": "freeai",
    }
    headers = {
        "Authorization": f"Bearer {Config.FREEAI_API_KEY}",
        "Content-Type": "application/json",
    }
    body = {
        "model": "auto/chat:free",
        "max_tokens": 450,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Return compact JSON only: narrative, velocity_score, is_cto, "
                    "dev_score, rugger_risk, whale_signal, influencer_heat, trader_score, "
                    "rug_warnings, experience_note."
                ),
            },
            {
                "role": "user",
                "content": f"Memory:\n{format_lessons()}\n\nCA: {ca}\nContext: {(text or '')[:1200]}",
            },
        ],
    }
    async with httpx.AsyncClient(timeout=25.0) as client:
        for attempt in range(3):
            r = await client.post(f"{Config.FREEAI_BASE_URL}/chat/completions", headers=headers, json=body)
            if r.status_code in TRANSIENT_STATUS:
                if attempt < 2:
                    await asyncio.sleep(min(max(float(r.headers.get("Retry-After", "2")), 1.5), 15.0))
                    continue
                return {**fail, "error": f"http_{r.status_code}"}
            r.raise_for_status()
            try:
                data = r.json()
            except Exception:
                if attempt < 2:
                    await asyncio.sleep(1.5)
                    continue
                return {**fail, "error": "invalid_json_response"}
            if not isinstance(data, dict):
                data = {}
            raw = str((((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or "")
            cleaned = FENCE_RE.sub("", raw.strip()).strip()
            s, e = cleaned.find("{"), cleaned.rfind("}")
            parsed: Dict[str, Any] = {}
            for cand in ([cleaned] + ([cleaned[s : e + 1]] if s != -1 and e > s else [])):
                try:
                    obj = json.loads(cand)
                    if isinstance(obj, dict):
                        parsed = obj
                        break
                except Exception:
                    pass
            out = {
                "ca": ca,
                "model_used": str(data.get("model") or "auto/chat:free"),
                "narrative": str(parsed.get("narrative") or "unknown"),
                "velocity_score": _clamp(parsed.get("velocity_score")),
                "is_cto": _bool(parsed.get("is_cto")),
                "dev_score": _clamp(parsed.get("dev_score")),
                "rugger_risk": _clamp(parsed.get("rugger_risk"), 50),
                "whale_signal": _clamp(parsed.get("whale_signal")),
                "influencer_heat": _clamp(parsed.get("influencer_heat")),
                "trader_score": _clamp(parsed.get("trader_score")),
                "rug_warnings": _strs(parsed.get("rug_warnings")),
                "experience_note": str(parsed.get("experience_note") or "").strip(),
                "source": "freeai",
            }
            await save_lesson(out)
            return out
    return {**fail, "error": "rate_limited_429"}


async def inspect_wallets(ca: str) -> Dict[str, Any]:
    return {"ca": ca, "smart_money_buys": 0, "cluster_risk": "unverified", "source": "stub"}


def compute_conviction(

    
