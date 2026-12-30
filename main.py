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

# ==============================================================================
# 1. CONFIG & ENV LOADER
# ==============================================================================
BASE_DIR = Path(__file__).resolve().parent


def _load_local_env() -> None:
    try:
        from dotenv import load_dotenv  # type: ignore

        load_dotenv()
    except ImportError:
        pass

    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_local_env()


def _require_env(name: str) -> str:
    value = os.getenv(name)
    if value is None or not value.strip():
        raise RuntimeError(f"Missing required env var: {name}")
    return value.strip()


def _get_float_env(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _get_int_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


class Config:
    TG_API_ID: int = int(_require_env("TG_API_ID"))
    TG_API_HASH: str = _require_env("TG_API_HASH")
    TG_SESSION_STRING: str = _require_env("TG_SESSION_STRING")
    TRENDING_CHAT: str = _require_env("TRENDING_CHAT")
    FREEAI_API_KEY: str = _require_env("FREEAI_API_KEY")

    ENGINE_B_URL: str = os.getenv("ENGINE_B_URL", "").strip()
    PORT: int = _get_int_env("PORT", 33385)
    SYSTEM_NAME: str = os.getenv("SYSTEM_NAME", "Selah Sniper Bot").strip() or "Selah Sniper Bot"
    FREEAI_BASE_URL: str = (
        os.getenv("FREEAI_BASE_URL", "https://www.freeai.com/api/v1").strip()
        or "https://www.freeai.com/api/v1"
    )
    MIN_LIQUIDITY_USD: float = _get_float_env("MIN_LIQUIDITY_USD", 5000.0)
    MIN_VOL_H1_USD: float = _get_float_env("MIN_VOL_H1_USD", 0.0)


# ==============================================================================
# 2. EXPERIENCE MEMORY (ATOMIC JSON)
# ==============================================================================
MEMORY_PATH = BASE_DIR / "experience_memory.json"
MAX_LESSONS = 60


def load_lessons() -> List[Dict[str, Any]]:
    if not MEMORY_PATH.exists():
        return []
    try:
        data = json.loads(MEMORY_PATH.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data[-MAX_LESSONS:]
    except Exception:
        pass
    return []


def format_lessons_for_prompt(limit: int = 8) -> str:
    lessons = load_lessons()[-limit:]
    if not lessons:
        return "No prior lessons logged yet."

    lines = []
    for item in lessons:
        ca_short = str(item.get("ca", ""))[:8]
        narrative = item.get("narrative", "unknown")
        rug_risk = item.get("rugger_risk", 50)
        warnings = ", ".join(item.get("rug_warnings") or [])
        note = str(item.get("experience_note") or "").strip()
        line = f"- {ca_short} ({narrative}, rug_risk={rug_risk})"
        if warnings:
            line += f" [red flags: {warnings}]"
        if note:
            line += f": {note}"
        lines.append(line)
    return "\n".join(lines)


def save_lesson(c_result: Dict[str, Any]) -> None:
    if not isinstance(c_result, dict) or c_result.get("source") != "freeai":
        return

    note = str(c_result.get("experience_note") or "").strip()
    warnings = c_result.get("rug_warnings") or []
    if not note and not warnings:
        return

    lessons = load_lessons()
    lessons.append(
        {
            "ts": int(time.time()),
            "ca": str(c_result.get("ca") or ""),
            "narrative": str(c_result.get("narrative") or "unknown"),
            "velocity_score": int(c_result.get("velocity_score", 0) or 0),
            "dev_score": int(c_result.get("dev_score", 0) or 0),
            "rugger_risk": int(c_result.get("rugger_risk", 50) or 50),
            "whale_signal": int(c_result.get("whale_signal", 0) or 0),
            "rug_warnings": [str(w) for w in warnings][:5],
            "experience_note": note[:220],
        }
    )
    lessons = lessons[-MAX_LESSONS:]

    tmp_path = MEMORY_PATH.with_suffix(".tmp")
    try:
        tmp_path.write_text(json.dumps(lessons, indent=2), encoding="utf-8")
        os.replace(tmp_path, MEMORY_PATH)
    except Exception:
        pass


# ==============================================================================
# 3. SHARED CONSTANTS & HELPERS
# ==============================================================================
SOL_CA_RE = re.compile(
    r"(?<![1-9A-HJ-NP-Za-km-z])[1-9A-HJ-NP-Za-km-z]{32,44}(?![1-9A-HJ-NP-Za-km-z])"
)
SYSTEM_PROGRAMS = {
    "11111111111111111111111111111111",
    "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
    "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
    "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL",
}
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", flags=re.IGNORECASE | re.MULTILINE)
_TRANSIENT_STATUS = {429, 500, 502, 503, 504}


def extract_solana_ca(text: str) -> Optional[str]:
    for match in SOL_CA_RE.findall(text or ""):
        if match not in SYSTEM_PROGRAMS:
            return match
    return None


def _extract_json_dict(raw_text: str) -> Dict[str, Any]:
    if not raw_text:
        return {}
    cleaned = _FENCE_RE.sub("", raw_text.strip()).strip()
    candidates = [cleaned]
    start, end = cleaned.find("{"), cleaned.rfind("}")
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
        return max(0, min(100, int(float(value))))
    except (TypeError, ValueError):
        return default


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


# ==============================================================================
# 4. ENGINE B (FASTAPI + DEXSCREENER VALIDATION)
# ==============================================================================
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
        "mode": "live-only",
        "engineA_tracked": STATE["engineA_tracked"],
        "validated_count": len(STATE["validated_tokens"]),
        "last_ingest_at": STATE["last_ingest_at"],
    }


async def fetch_dexscreener_solana(client: httpx.AsyncClient, ca: str) -> Optional[Dict[str, Any]]:
    url = f"https://api.dexscreener.com/latest/dex/tokens/{ca}"
    try:
        r = await client.get(url)
        if r.status_code != 200:
            return None
        data = r.json()
    except Exception:
        return None

    if not isinstance(data, dict):
        return None
    pairs = [
        p
        for p in (data.get("pairs") or [])
        if isinstance(p, dict) and p.get("chainId") == "solana"
    ]
    if not pairs:
        return None
    pairs.sort(
        key=lambda p: float(((p.get("liquidity") or {}).get("usd")) or 0.0),
        reverse=True,
    )
    return pairs[0]


async def process_trending(payload: TrendingPayload) -> Dict[str, Any]:
    STATE["engineA_tracked"] += 1
    STATE["last_ingest_at"] = int(time.time())

    cas = [
        c
        for c in dict.fromkeys(SOL_CA_RE.findall(payload.text or ""))
        if c not in SYSTEM_PROGRAMS
    ]
    results = []

    async with httpx.AsyncClient(timeout=10.0) as client:
        for ca in cas:
            pair = await fetch_dexscreener_solana(client, ca)
            liq = float((((pair or {}).get("liquidity") or {}).get("usd")) or 0.0)
            vol_h1 = float((((pair or {}).get("volume") or {}).get("h1")) or 0.0)
            dex_id = str((pair or {}).get("dexId") or "unknown")
            passed = liq >= Config.MIN_LIQUIDITY_USD and vol_h1 >= Config.MIN_VOL_H1_USD

            record = {
                "ca": ca,
                "dex": dex_id,
                "liquidity_usd": liq,
                "volume_h1_usd": vol_h1,
                "passed_b": passed,
                "updated_at": int(time.time()),
            }
            STATE["validated_tokens"][ca] = record
            results.append(record)

    if len(STATE["validated_tokens"]) > 2000:
        for k in list(STATE["validated_tokens"].keys())[:-1000]:
            STATE["validated_tokens"].pop(k, None)

    primary_ca = results[0]["ca"] if results else None
    any_passed = any(r["passed_b"] for r in results) if results else False

    return {
        "tracked": True,
        "count": STATE["engineA_tracked"],
        "ca": primary_ca,
        "passed_b": any_passed,
        "results": results,
    }


@app.post("/ingest/trending")
async def ingest_trending(payload: TrendingPayload):
    return await process_trending(payload)


# ==============================================================================
# 5. ENGINES C, D, E, F
# ==============================================================================
async def score_narrative(ca: str, context_text: str) -> Dict[str, Any]:
    base_url = Config.FREEAI_BASE_URL.rstrip("/")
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
    if not Config.FREEAI_API_KEY:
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

    try:
        recent_memory = format_lessons_for_prompt(limit=8)
    except Exception:
        recent_memory = "No prior lessons logged yet."

    headers = {
        "Authorization": f"Bearer {Config.FREEAI_API_KEY}",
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
                return {**default_fail, "error": f"http_{r.status_code}", "source": "freeai"}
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

            result = {
                "ca": ca,
                "model_used": str(data.get("model") or "auto/chat:free").strip() or "auto/chat:free",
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
            try:
                save_lesson(result)
            except Exception:
                pass
            return result

    return {**default_fail, "error": "rate_limited_429", "source": "freeai"}


async def inspect_wallets(ca: str) -> Dict[str, Any]:
    return {"ca": ca, "smart_money_buys": 0, "cluster_risk": "unverified", "source": "stub"}


def compute_conviction(
    engine_b: Dict[str, Any],
    engine_c: Dict[str, Any],
    engine_d: Dict[str, Any],
) -> Dict[str, Any]:
    base = 50 if engine_b.get("passed_b") else 10
    velocity = int(engine_c.get("velocity_score", 0) or 0)
    cto_bonus = 10 if engine_c.get("is_cto") else 0
    smart_buys = int(engine_d.get("smart_money_buys", 0) or 0)
    rug_risk = int(engine_c.get("rugger_risk", 50) or 50)
    rug_penalty = 20 if rug_risk >= 80 else (10 if rug_risk >= 60 else 0)
    score = max(
        0,
        min(100, base + round(velocity * 0.35) + cto_bonus + min(smart_buys * 5, 15) - rug_penalty),
    )
    return {
        "ca": engine_b.get("ca"),
        "conviction_score": score,
        "narrative": engine_c.get("narrative", "unknown"),
        "rugger_risk": rug_risk,
        "calibration_source": "b+c+d+rug",
    }


async def dispatch_alert(alert: Dict[str, Any]) -> Dict[str, Any]:
    return {"dispatched": False, "reason": "stub", "ca": alert.get("ca")}


# ==============================================================================
# 6. ENGINE A (TELETHON LISTENER + PIPELINE)
# ==============================================================================
def _parse_chat_target(raw: str):
    raw = (raw or "").strip()
    return int(raw) if raw.lstrip("-").isdigit() else raw


def _extract_extra_urls(event) -> str:
    msg = getattr(event, "message", None)
    entities = getattr(msg, "entities", None) or []
    return " ".join(str(getattr(ent, "url")) for ent in entities if getattr(ent, "url", None))


async def _run_downstream_pipeline(ca: str, text: str, engine_b_result: dict, message_id: int) -> None:
    print(f"[{Config.SYSTEM_NAME} | Pipeline] START msg={message_id} ca={ca[:8]}...")
    try:
        c_res = await score_narrative(ca, text)
        d_res = await inspect_wallets(ca)
        e_res = compute_conviction(engine_b_result, c_res, d_res)
        alert = {
            "ca": ca,
            "message_id": message_id,
            "engine_b": engine_b_result,
            "engine_c": c_res,
            "engine_d": d_res,
            "engine_e": e_res,
        }
        f_res = await dispatch_alert(alert)

        rug_risk = c_res.get("rugger_risk", "?")
        c_err = c_res.get("error")
        err_tag = f" c_err={c_err}" if c_err else ""
        note = str(c_res.get("experience_note") or "").strip().replace("\n", " ")[:70]
        note_tag = f" note='{note}'" if note else ""

        print(
            f"[{Config.SYSTEM_NAME} | Pipeline] DONE msg={message_id} ca={ca[:8]}... "
            f"vel={c_res.get('velocity_score', 0)} cto={c_res.get('is_cto', False)} "
            f"rug={rug_risk} score={e_res.get('conviction_score', 0)} "
            f"dispatched={f_res.get('dispatched', False)}{err_tag}{note_tag}"
        )
    except Exception as exc:
        err_name = type(exc).__name__
        detail = repr(exc) if str(exc) or repr(exc) else err_name
        print(f"[{Config.SYSTEM_NAME} | Pipeline] ERROR msg={message_id} ({err_name}): {detail}")


async def run_engine_a() -> None:
    target = _parse_chat_target(Config.TRENDING_CHAT)
    client = TelegramClient(
        StringSession(Config.TG_SESSION_STRING),
        Config.TG_API_ID,
        Config.TG_API_HASH,
    )
    await client.start()
    entity = await client.get_entity(target)
    title = getattr(entity, "title", None) or getattr(entity, "username", str(target))
    print(f"[{Config.SYSTEM_NAME} | Engine A] Listening to 1 chat(s): [{title}]")

    base_url = Config.ENGINE_B_URL.rstrip("/")
    use_http = bool(base_url)
    ingest_url = f"{base_url}/ingest/trending" if use_http else ""

    seen_recent = deque(maxlen=500)
    seen_set = set()
    pipeline_sem = asyncio.Semaphore(1)
    inflight_tasks = set()

    async def _enqueue_pipeline(ca: str, text: str, b_payload: dict, message_id: int) -> None:
        async with pipeline_sem:
            await _run_downstream_pipeline(ca, text, b_payload, message_id)

    async with httpx.AsyncClient(timeout=15.0) as http:
        @client.on(events.NewMessage(chats=entity))
        async def on_new_message(event):
            text = (event.raw_text or "").strip()
            extra_urls = _extract_extra_urls(event)
            combined_text = f"{text}\n{extra_urls}".strip() if extra_urls else text
            if not combined_text:
                return

            payload = TrendingPayload(chat=str(title), text=combined_text, message_id=event.id)
            b_summary = {"ca": None, "passed_b": False, "tracked": False}

            try:
                if use_http:
                    resp = await http.post(ingest_url, json=payload.model_dump())
                    ok = 200 <= resp.status_code < 300
                    b_summary = {"c
