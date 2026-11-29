# modules/np1.py
import asyncio

async def start(client, thread_id, log):
    log("np1: starting")
    count = 0
    try:
        while True:
            count += 1
            try:
                if thread_id:
                    res = client.send_message(thread_id, f"🔥 NP1 ACTIVE #{count} 🔥")
                    if asyncio.iscoroutine(res):
                        await res
                    log(f"np1: sent #{count}")
                await asyncio.sleep(3)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log(f"np1 send err: {e}")
                await asyncio.sleep(5)
    except asyncio.CancelledError:
        log("np1: stopped")
        raise
