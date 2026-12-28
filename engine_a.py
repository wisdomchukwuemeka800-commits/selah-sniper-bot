import asyncio
import httpx
from telethon import TelegramClient, events
from telethon.sessions import StringSession
import config
import engine_b


def parse_chat_target(raw: str):
    raw = raw.strip()
    if raw.lstrip("-").isdigit():
        return int(raw)
    return raw


async def run_engine_a():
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

    use_http = bool(config.ENGINE_B_URL)
    ingest_url = f"{config.ENGINE_B_URL}/ingest/trending" if use_http else ""

    async with httpx.AsyncClient(timeout=15.0) as http:
        @client.on(events.NewMessage(chats=entity))
        async def on_new_message(event):
            text = (event.raw_text or "").strip()
            if not text:
                return
            payload = engine_b.TrendingPayload(
                chat=str(title),
                text=text,
                message_id=event.id,
            )
            try:
                if use_http:
                    resp = await http.post(ingest_url, json=payload.model_dump())
                    print(f"[{config.SYSTEM_NAME} | Engine A] Forwarded msg={event.id} -> HTTP {resp.status_code}")
                else:
                    res = await engine_b.process_trending(payload)
                    print(f"[{config.SYSTEM_NAME} | Engine A] Ingested msg={event.id} -> tracked={res['tracked']}")
            except Exception as exc:
                print(f"[{config.SYSTEM_NAME} | Engine A] Ingest error: {exc}")

        try:
            await client.run_until_disconnected()
        finally:
            await client.disconnect()


if __name__ == "__main__":
    asyncio.run(run_engine_a())
  
