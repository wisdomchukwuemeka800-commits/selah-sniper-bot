import asyncio
import uvicorn
import config
import engine_a
import engine_b


async def main():
    uv_cfg = uvicorn.Config(
        engine_b.app,
        host="0.0.0.0",
        port=config.PORT,
        log_level="info",
    )
    server = uvicorn.Server(uv_cfg)

    tasks = [
        asyncio.create_task(server.serve(), name="engine_b_api"),
        asyncio.create_task(engine_a.run_engine_a(), name="engine_a_listener"),
    ]
    done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)

    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)

    for task in done:
        exc = task.exception()
        if exc:
            raise exc


if __name__ == "__main__":
    asyncio.run(main())
    
