import asyncio, os

_HERE = os.path.dirname(os.path.abspath(__file__))
TXT_FILE = os.path.join(_HERE, "np1.txt")

def _load():
    if os.path.exists(TXT_FILE):
        try:
            with open(TXT_FILE, "r", encoding="utf-8") as f:
                lines = [l.strip() for l in f if l.strip() and not l.strip().startswith("#")]
            if lines:
                return lines
        except Exception:
            pass
    return ["🔥 NP1 ACTIVE 🔥"]

async def start(client, thread_id, log, time_sec=3, name="session"):
    msgs = _load()
    log(f"np1 started · name={name} · time={time_sec}s · msgs={len(msgs)}")
    i = 0
    try:
        while True:
            if thread_id:
                try:
                    res = client.sendMessage(msgs[i % len(msgs)], thread_id)
                    if asyncio.iscoroutine(res):
                        await res
                    i += 1
                except Exception as e:
                    log(f"np1 send err: {e}")
            await asyncio.sleep(max(1, time_sec))
    except asyncio.CancelledError:
        log(f"np1 stopped ({name})")
        raise
