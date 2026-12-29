import re
import time
from typing import Any, Dict, Optional

import httpx
from fastapi import FastAPI
from pydantic import BaseModel

import config

SOL_CA_RE = re.compile(
    r"(?<![1-9A-HJ-NP-Za-km-z])[1-9A-HJ-NP-Za-km-z]{32,44}(?![1-9A-HJ-NP-Za-km-z])"
)
SYSTEM_PROGRAMS = {
    "11111111111111111111111111111111",
    "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
    "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
    "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL",
}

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
    message_id: Optional[int] = None


@app.get("/health")
def health():
    return {
        "status": "ok",
        "system": getattr(config, "SYSTEM_NAME", "Selah Sniper Bot"),
        "mode": "live-only",
        "engineA_tracked": STATE["engineA_tracked"],
        "validated_count": len(STATE["validated_tokens"]),
        "last_ingest_at": STATE["last_ingest_at"],
    }


async def fetch_dexscreener_solana(
    client: httpx.AsyncClient, ca: str
) -> Optional[Dict[str, Any]]:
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

    min_liq = float(getattr(config, "MIN_LIQUIDITY_USD", 5000.0) or 0.0)
    min_vol_h1 = float(getattr(config, "MIN_VOL_H1_USD", 0.0) or 0.0)

    raw_cas = SOL_CA_RE.findall(payload.text or "")
    cas = [c for c in dict.fromkeys(raw_cas) if c not in SYSTEM_PROGRAMS]
    results = []

    async with httpx.AsyncClient(timeout=10.0) as client:
        for ca in cas:
            pair = await fetch_dexscreener_solana(client, ca)
            liq = float((((pair or {}).get("liquidity") or {}).get("usd")) or 0.0)
            vol_h1 = float((((pair or {}).get("volume") or {}).get("h1")) or 0.0)
            dex_id = str((pair or {}).get("dexId") or "unknown")
            passed = liq >= min_liq and vol_h1 >= min_vol_h1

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

    # Cap in-memory token cache so Botkeep's 456MB RAM stays comfortable
    if len(STATE["validated_tokens"]) > 2000:
        oldest_keys = list(STATE["validated_tokens"].keys())[:-1000]
        for k in oldest_keys:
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
    
