import re
import time
from typing import Any, Dict
import httpx
from fastapi import FastAPI
from pydantic import BaseModel
import config

SOL_CA_RE = re.compile(r"\b[1-9A-HJ-NP-Za-km-z]{32,44}\b")

app = FastAPI(title="Selah Sniper Bot - Engine B (Hunter)")

STATE: Dict[str, Any] = {
    "started_at": int(time.time()),
    "engineA_tracked": 0,
    "validated_tokens": {},
    "last_ingest_at": None,
}


class TrendingPayload(BaseModel):
    chat: str
    text: str
    message_id: int | None = None


@app.get("/health")
def health():
    return {
        "status": "ok",
        "system": config.SYSTEM_NAME,
        "mode": "live-only",
        "engineA_tracked": STATE["engineA_tracked"],
        "validated_count": len(STATE["validated_tokens"]),
        "last_ingest_at": STATE["last_ingest_at"],
    }


async def fetch_dexscreener_solana(client: httpx.AsyncClient, ca: str) -> Dict[str, Any] | None:
    url = f"https://api.dexscreener.com/latest/dex/tokens/{ca}"
    r = await client.get(url)
    if r.status_code != 200:
        return None
    data = r.json()
    pairs = [p for p in (data.get("pairs") or []) if p.get("chainId") == "solana"]
    if not pairs:
        return None
    pairs.sort(key=lambda p: float((p.get("liquidity") or {}).get("usd") or 0.0), reverse=True)
    return pairs[0]


async def process_trending(payload: TrendingPayload) -> Dict[str, Any]:
    STATE["engineA_tracked"] += 1
    STATE["last_ingest_at"] = int(time.time())

    cas = list(dict.fromkeys(SOL_CA_RE.findall(payload.text)))
    results = []

    async with httpx.AsyncClient(timeout=10.0) as client:
        for ca in cas:
            pair = await fetch_dexscreener_solana(client, ca)
            liq = float(((pair or {}).get("liquidity") or {}).get("usd") or 0.0)
            vol_h1 = float(((pair or {}).get("volume") or {}).get("h1") or 0.0)
            dex_id = (pair or {}).get("dexId", "unknown")
            passed = liq >= config.MIN_LIQUIDITY_USD and vol_h1 >= config.MIN_VOL_H1_USD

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

    return {"tracked": STATE["engineA_tracked"], "results": results}


@app.post("/ingest/trending")
async def ingest_trending(payload: TrendingPayload):
    return await process_trending(payload)
  
