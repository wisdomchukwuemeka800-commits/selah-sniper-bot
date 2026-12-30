import asyncio, json, os, re, time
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
SOL_CA_RE = re.compile(r"(?<![1-9A-HJ-NP-Za-km-z])[1-9A-HJ-NP-Za-km-z]{32,44}(?![1-9A-HJ-NP-Za-km-z])")
SYS_PROGS = {"11111111111111111111111111111111", "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA", "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb", "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"}
FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", flags=re.I | re.M)

def _env(k: str, d: str = "", req: bool = False) -> str:
    v = os.getenv(k, d).strip()
    if req and not v:
        raise RuntimeError(f"Missing env: {k}")
    return v

class Config:
    TG_API_ID = int(_env("TG_API_ID", req=True))
    TG_API_HASH = _env("TG_API_HASH", req=True)
    TG_SESSION_STRING = _env("TG_SESSION_STRING", req=True)
    TRENDING_CHAT = _env("TRENDING_CHAT", req=True)
    FREEAI_API_KEY = _env("FREEAI_API_KEY", req=True)
    FREEAI_BASE_URL = _env("FREEAI_BASE_URL", "https://www.freeai.com/api/v1").rstrip("/")
    ENGINE_B_URL = _env("ENGINE_B_URL", "").rstrip("/")
    PORT = int(_env("PORT", "33385") or "33385")
    SYSTEM_NAME = _env("SYSTEM_NAME", "Selah Sniper Bot") or "Selah Sniper Bot"
    MIN_LIQUIDITY_USD = float(_env("MIN_LIQUIDITY_USD", "5000") or "5000")
    MIN_VOL_H1_USD = float(_env("MIN_VOL_H1_USD", "0") or "0")
    SUPABASE_URL = _env("SUPABASE_URL", "").rstrip("/")
    SUPABASE_KEY = _env("SUPABASE_KEY", "")
    SUPABASE_TABLE = _env("SUPABASE_TABLE", "experience_memory")

def _clamp(v: Any, d: int = 0) -> int:
    try: return max(0, min(100, int(float(v))))
    except Exception: return d

def _bool(v: Any) -> bool:
    return v if isinstance(v, bool) else str(v).strip().lower() in {"true", "1", "yes", "y"}

def _strs(v: Any) -> List[str]:
    if isinstance(v, list): return [str(x).strip() for x in v if str(x).strip()][:5]
    return [str(v).strip()] if isinstance(v, str) and v.strip() else []

def load_lessons() -> List[Dict[str, Any]]:
    if not MEMORY_PATH.exists(): return []
    try:
        data = json.loads(MEMORY_PATH.read_text(encoding="utf-8"))
        return data[-60:] if isinstance(data, list) else []
    except Exception: return []

def format_lessons(limit: int = 8) -> str:
    rows = load_lessons()[-limit:]
    if not rows: return "No prior lessons logged yet."
    return "\n".join(
        f"- {str(r.get('ca',''))[:8]} ({r.get('narrative','unknown')}, rug={r.get('rugger_risk',50)}): {r.get('experience_note','')}"
        for r in rows
    )

async def _sync_supabase(row: Dict[str, Any]) -> None:
    if not Config.SUPABASE_URL or not Config.SUPABASE_KEY: return
    headers = {"apikey": Config.SUPABASE_KEY, "Authorization": f"Bearer {Config.SUPABASE_KEY}", "Content-Type": "application/json", "Prefer": "resolution=merge-duplicates"}
    try:
        async with httpx.AsyncClient(timeout=8.0) as c:
            await c.post(f"{Config.SUPABASE_URL}/rest/v1/{Config.SUPABASE_TABLE}", headers=headers, json=row)
    except Exception: pass

async def save_lesson(res: Dict[str, Any]) -> None:
    if res.get("source") != "freeai": return
    note = str(res.get("experience_note") or "").strip()
    warns = res.get("rug_warnings") or []
    if not note and not warns: return
    row = {"ts": int(time.time()), "ca": res.get("ca", ""), "narrative": res.get("narrative", "unknown"), "velocity_score": res.get("velocity_score", 0), "dev_score": res.get("dev_score", 0), "rugger_risk": res.get("rugger_risk", 50), "whale_signal": res.get("whale_signal", 0), "rug_warnings": warns[:5], "experience_note": note[:220]}
    lessons = (load_lessons() + [row])[-60:]
    tmp = MEMORY_PATH.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(lessons, indent=2), encoding="utf-8")
        os.replace(tmp, MEMORY_PATH)
    except Exception: pass
    await _sync_supabase(row)

app = FastAPI(title=f"{Config.SYSTEM_NAME} - Engine B")
STATE: Dict[str, Any] = {"started_at": int(time.time()), "engineA_tracked": 0, "validated_tokens": {}, "last_ingest_at": None}

class TrendingPayload(BaseModel):
    chat: str
    text: str
    message_id: Optional[int] = None

@app.get("/health")
def health():
    return {"status": "ok", "system": Config.SYSTEM_NAME, "tracked": STATE["engineA_tracked"], "validated": len(STATE["validated_tokens"])}

async def process_trending(payload: TrendingPayload) -> Dict[str, Any]:
    STATE["engineA_tracked"] += 1
    STATE["last_ingest_at"] = int(time.time())
    cas = [c for c in dict.fromkeys(SOL_CA_RE.findall(payload.text or "")) if c not in SYS_PROGS]
    results = []
    async with httpx.AsyncClient(timeout=10.0) as client:
        for ca in cas:
            pair = None
            try:
                r = await client.get(f"https://api.dexscreener.com/latest/dex/tokens/{ca}")
                if r.status_code == 200:
                    pairs = [p for p in (r.json().get("pairs") or []) if p.get("chainId") == "solana"]
                    pairs.sort(key=lambda p: float(((p.get("liquidity") or {}).get("usd")) or 0.0), reverse=True)
                    pair = pairs[0] if pairs else None
            except Exception: pass
            liq = float((((pair or {}).get("liquidity") or {}).get("usd")) or 0.0)
            vol = float((((pair or {}).get("volume") or {}).get("h1")) or 0.0)
            rec = {"ca": ca, "dex": (pair or {}).get("dexId", "unknown"), "liquidity_usd": liq, "volume_h1_usd": vol, "passed_b": liq >= Config.MIN_LIQUIDITY_USD and vol >= Config.MIN_VOL_H1_USD, "updated_at": int(time.time())}
            STATE["validated_tokens"][ca] = rec
            results.append(rec)
    return {"tracked": True, "ca": results[0]["ca"] if results else None, "passed_b": any(x["passed_b"] for x in results), "results": results}

@app.post("/ingest/trending")
async def ingest_trending(payload: TrendingPayload):
    return await process_trending(payload)

async def score_narrative(ca: str, text: str) -> Dict[str, Any]:
    fail = {"ca": ca, "model_used": "auto/chat:free", "narrative": "unknown", "velocity_score": 0, "is_cto": False, "dev_score": 0, "rugger_risk": 50, "whale_signal": 0, "influencer_heat": 0, "trader_score": 0, "rug_warnings": [], "experience_note": "", "source": "freeai"}
    headers = {"Authorization": f"Bearer {Config.FREEAI_API_KEY}", "Content-Type": "application/json"}
    body = {"model": "auto/chat:free", "max_tokens": 450, "messages": [{"role": "system", "content": "Return compact JSON only: narrative, velocity_score, is_cto, dev_score, rugger_risk, whale_signal, influencer_heat, trader_score, rug_warnings, experience_note."}, {"role": "user", "content": f"Memory:\n{format_lessons()}\n\nCA: {ca}\nContext: {(text or '')[:1200]}"}]}
    async with httpx.AsyncClient(timeout=25.0) as client:
        for attempt in range(3):
            r = await client.post(f"{Config.FREEAI_BASE_URL}/chat/completions", headers=headers, json=body)
            if r.status_code in {429, 500, 502, 503, 504}:
                if attempt < 2: await asyncio.sleep(min(max(float(r.headers.get("Retry-After", "2")), 1.5), 15.0)); continue
                return {**fail, "error": f"http_{r.status_code}"}
            r.raise_for_status()
            data = r.json() if isinstance(r.json(), dict) else {}
            raw = str((((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or "")
            cleaned = FENCE_RE.sub("", raw.strip()).strip()
            s, e = cleaned.find("{"), cleaned.rfind("}")
            parsed = {}
            for cand in ([cleaned] + ([cleaned[s:e+1]] if s != -1 and e > s else [])):
                try:
                    obj = json.loads(cand)
                    if isinstance(obj, dict): parsed = obj; break
                except Exception: pass
            out = {"ca": ca, "model_used": str(data.get("model") or "auto/chat:free"), "narrative": str(parsed.get("narrative") or "unknown"), "velocity_score": _clamp(parsed.get("velocity_score")), "is_cto": _bool(parsed.get("is_cto")), "dev_score": _clamp(parsed.get("dev_score")), "rugger_risk": _clamp(parsed.get("rugger_risk"), 50), "whale_signal": _clamp(parsed.get("whale_signal")), "influencer_heat": _clamp(parsed.get("influencer_heat")), "trader_score": _clamp(parsed.get("trader_score")), "rug_warnings": _strs(parsed.get("rug_warnings")), "experience_note": str(parsed.get("experience_note") or "").strip(), "source": "freeai"}
            await save_lesson(out)
            return out
    return {**fail, "error": "rate_limited_429"}

def compute_conviction(b: Dict[str, Any], c: Dict[str, Any]) -> Dict[str, Any]:
    rug = int(c.get("rugger_risk", 50) or 50)
    pen = 20 if rug >= 80 else (10 if rug >= 60 else 0)
    score = max(0, min(100, (50 if b.get("passed_b") else 10) + round(int(c.get("velocity_score", 0) or 0) * 0.35) + (10 if c.get("is_cto") else 0) - pen))
    return {"ca": b.get("ca"), "conviction_score": score, "narrative": c.get("narrative", "unknown"), "rugger_risk": rug}

async def run_engine_a() -> None:
    target = int(Config.TRENDING_CHAT) if Config.TRENDING_CHAT.lstrip("-").isdigit() else Config.TRENDING_CHAT
    client = TelegramClient(StringSession(Config.TG_SESSION_STRING), Config.TG_API_ID, Config.TG_API_HASH)
    await client.start()
    entity = await client.get_entity(target)
    title = getattr(entity, "title", None) or getattr(entity, "username", str(target))
    print(f"[{Config.SYSTEM_NAME} | Engine A] Listening to 1 chat(s): [{title}]")
    seen_q, seen_s, sem, tasks = deque(maxlen=500), set(), asyncio.Semaphore(1), set()

    async def pipeline(ca: str, text: str, b_res: Dict[str, Any], msg_id: int) -> None:
        async with sem:
            print(f"[{Config.SYSTEM_NAME} | Pipeline] START msg={msg_id} ca={ca[:8]}...")
            try:
                c_res = await score_narrative(ca, text)
                e_res = compute_conviction(b_res, c_res)
                print(f"[{Config.SYSTEM_NAME} | Pipeline] DONE msg={msg_id} ca={ca[:8]}... vel={c_res.get('velocity_score',0)} rug={c_res.get('rugger_risk','?')} score={e_res['conviction_score']} note='{str(c_res.get('experience_note',''))[:70]}'")
            except Exception as exc:
                print(f"[{Config.SYSTEM_NAME} | Pipeline] ERROR msg={msg_id} ({type(exc).__name__}): {exc!r}")

    async with httpx.AsyncClient(timeout=15.0) as http:
        @client.on(events.NewMessage(chats=entity))
        async def on_msg(event):
            urls = " ".join(str(getattr(ent, "url")) for ent in (getattr(event.message, "entities", None) or []) if getattr(ent, "url", None))
            text = f"{(event.raw_text or '').strip()}\n{urls}".strip()
            if not text: return
            payload = TrendingPayload(chat=str(title), text=text, message_id=event.id)
            try:
                if Config.ENGINE_B_URL:
                    resp = await http.post(f"{Config.ENGINE_B_URL}/ingest/trending", json=payload.model_dump())
                    data = resp.json() if resp.status_code < 300 else {}
                    b_sum = {"ca": data.get("ca"), "passed_b": 200 <= resp.status_code < 300, "tracked": 200 <= resp.status_code < 300}
                else:
                    res = await process_trending(payload)
                    b_sum = {"ca": res.get("ca"), "passed_b": bool(res.get("passed_b", True)), "tracked": True}
            except Exception as exc:
                print(f"[{Config.SYSTEM_NAME} | Engine A] Ingest error: {exc!r}"); return
            ca = b_sum.get("ca") or next((m for m in SOL_CA_RE.findall(text) if m not in SYS_PROGS), None)
            if not ca: return
            key = f"{ca}:{event.id}"
            if key in seen_s: return
            if len(seen_q) == seen_q.maxlen: seen_s.discard(seen_q.popleft())
            seen_q.append(key); seen_s.add(key)
            t = asyncio.create_task(pipeline(ca, text, {"ca": ca, "passed_b": b_sum["passed_b"]}, event.id))
            tasks.add(t); t.add_done_callback(tasks.discard)
        try: await client.run_until_disconnected()
        finally:
            if tasks: await asyncio.gather(*tasks, return_exceptions=True)
            await client.disconnect()

async def main() -> None:
    server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=Config.PORT, log_level="info"))
    done, pending = await asyncio.wait([asyncio.create_task(server.serve()), asyncio.create_task(run_engine_a())], return_when=asyncio.FIRST_EXCEPTION)
    for t in pending: t.cancel()
    await asyncio.gather(*pending, return_exceptions=True)
    for t in done:
        if t.exception(): raise t.exception()

if __name__ == "__main__":
    asyncio.run(main())
    
