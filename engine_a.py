import asyncio
import re
from collections import deque
from typing import Optional

import httpx
from telethon import TelegramClient, events
from telethon.sessions import StringSession

import config
import engine_b
import engine_c
import engine_d
import engine_e
import engine_f

# Matches 32-44 char base58 Solana addresses even inside URLs or glued to punctuation
SOLANA_CA_RE = re.compile(
    r"(?<![1-9A-HJ-NP-Za-km-z])[1-9A-HJ-NP-Za-km-z]{32,44}(?![1-9A-HJ-NP-Za-km-z])"
)
SYSTEM_PROGRAMS = {
    "11111111111111111111111111111111",
    "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
    "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
    "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL",
}


def parse_chat_target(raw: str):
    raw = (raw or "").strip()
    if raw.lstrip("-").isdigit():
        return int(raw)
    return raw


def extract_solana_ca(text: str) -> Optional[str]:
    for match in SOLANA_CA_RE.findall(text or ""):
        if match not in SYSTEM_PROGRAMS:
            return match
    return None


def _extract_extra_urls(event) -> str:
    urls = []
    msg = getattr(event, "message", None)
    entities = getattr(msg, "entities", None) or []
    for ent in entities:
        url = getattr(ent, "url", None)
        if url:
            urls.append(str(url))
    return " ".join(urls)


async def _run_downstream_pipeline(
    ca: str,
    text: str,
    engine_b_result: dict,
    message_id: int,
) -> None:
    print(f"[{config.SYSTEM_NAME} | Pipeline] START msg={message_id} ca={ca[:8]}...")
    try:
        c_res = await engine_c.score_narrative(ca, text)
        d_res = await engine_d.inspect_wallets(ca)
        e_res = engine_e.compute_conviction(engine_b_result, c_res, d_res)

        alert = {
            "ca": ca,
            "message_id": message_id,
            "engine_b": engine_b_result,
            "engine_c": c_res,
            "engine_d": d_res,
            "engine_e": e_res,
        }
        f_res = await engine_f.dispatch_alert(alert)

        rug_risk = c_res.get("rugger_risk", "?")
        c_err = c_res.get("error")
        err_tag = f" c_err={c_err}" if c_err else ""
        note = str(c_res.get("experience_note") or "").strip().replace("\n", " ")[:70]
        note_tag = f" note='{note}'" if note else ""

        print(
            f"[{config.SYSTEM_NAME} | Pipeline] DONE msg={message_id} ca={ca[:8]}... "
            f"vel={c_res.get('velocity_score', 0)} cto={c_res.get('is_cto', False)} "
            f"rug={rug_risk} score={e_res.get('conviction_score', 0)} "
            f"dispatched={f_res.get('dispatched', False)}{err_tag}{note_tag}"
        )
    except Exception as exc:
        err_name = type(exc).__name__
        detail = repr(exc) if str(exc) or repr(exc) else err_name
        print(f"[{config.SYSTEM_NAME} | Pipeline] ERROR msg={message_id} ({err_name}): {detail}")


async def run_engine_a() -> None:
    target = parse_chat_target(config.TRENDING_CHAT)
    client = TelegramClient(
        StringSession(config.TG_SESSION_STRING),
        config.TG_API_ID,
        config.TG_API_HASH,
    )

    await client.start()
    entity = await client.get_entity(target)
    title = getattr(entity, "title", None) or getattr(entity, "username", str(target))
    print(f"[{config.SYSTEM_NAME} | Engine A] Listening to 1 chat(s): [{title}]")

    base_url = (getattr(config, "ENGINE_B_URL", "") or "").strip().rstrip("/")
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

            payload = engine_b.TrendingPayload(
                chat=str(title),
                text=combined_text,
                message_id=event.id,
            )

            b_summary = {"ca": None, "passed_b": False, "tracked": False}
            try:
                if use_http:
                    resp = await http.post(ingest_url, json=payload.model_dump())
                    ok = 200 <= resp.status_code < 300
                    b_summary = {"ca": None, "passed_b": ok, "tracked": ok}
                    if ok:
                        try:
                            data = resp.json()
                            if isinstance(data, dict):
                                b_summary["ca"] = data.get("ca")
                                b_summary["tracked"] = bool(data.get("tracked", ok))
                        except Exception:
                            pass
                    print(
                        f"[{config.SYSTEM_NAME} | Engine A] Forwarded msg={event.id} "
                        f"-> HTTP {resp.status_code}"
                    )
                else:
                    res = await engine_b.process_trending(payload)
                    if isinstance(res, dict):
                        tracked = bool(res.get("tracked", True))
                        b_summary = {
                            "ca": res.get("ca"),
                            "passed_b": tracked,
                            "tracked": tracked,
                        }
                    else:
                        b_summary = {"ca": None, "passed_b": True, "tracked": True}
                    print(
                        f"[{config.SYSTEM_NAME} | Engine A] Ingested msg={event.id} "
                        f"-> tracked={b_summary['tracked']}"
                    )
            except Exception as exc:
                err_name = type(exc).__name__
                print(f"[{config.SYSTEM_NAME} | Engine A] Ingest error ({err_name}): {exc!r}")
                return

            ca = b_summary.get("ca") or extract_solana_ca(combined_text)
            if not ca:
                preview = combined_text.replace("\n", " ")[:60]
                print(
                    f"[{config.SYSTEM_NAME} | Engine A] msg={event.id} skipped (no CA found) "
                    f"| preview='{preview}'"
                )
                return

            dedupe_key = f"{ca}:{event.id}"
            if dedupe_key in seen_set:
                return
            if len(seen_recent) == seen_recent.maxlen:
                oldest = seen_recent.popleft()
                seen_set.discard(oldest)
            seen_recent.append(dedupe_key)
            seen_set.add(dedupe_key)

            b_payload = {
                "ca": ca,
                "passed_b": bool(b_summary.get("passed_b", True)),
                "tracked": bool(b_summary.get("tracked", True)),
            }

            task = asyncio.create_task(_enqueue_pipeline(ca, combined_text, b_payload, event.id))
            inflight_tasks.add(task)
            task.add_done_callback(inflight_tasks.discard)

        try:
            await client.run_until_disconnected()
        finally:
            if inflight_tasks:
                await asyncio.gather(*inflight_tasks, return_exceptions=True)
            await client.disconnect()


if __name__ == "__main__":
    asyncio.run(run_engine_a())
    
