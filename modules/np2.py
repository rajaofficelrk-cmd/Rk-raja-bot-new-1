# modules/np2.py
import asyncio

async def start(client, thread_id, log):
    log("np2: starting")
    messages = [
        "⚡ RK RAJA XWD ⚡",
        "👑 BOT ONLINE 👑",
        "🔥 GROUP SECURED 🔥",
    ]
    i = 0
    try:
        while True:
            try:
                if thread_id:
                    res = client.send_message(thread_id, messages[i % len(messages)])
                    if asyncio.iscoroutine(res):
                        await res
                    i += 1
                    log(f"np2: sent #{i}")
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log(f"np2 send err: {e}")
                await asyncio.sleep(6)
    except asyncio.CancelledError:
        log("np2: stopped")
        raise
