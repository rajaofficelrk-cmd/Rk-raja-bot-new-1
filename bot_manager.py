# bot_manager.py
import os, random, time, asyncio, importlib.util, threading, traceback
from config import (
    MODULES_DIR, MAX_BOTS_PER_INSTANCE, MAX_LOGS,
    DEFAULT_ALERT_TEXT, DEFAULT_PREFIX,
    PHOTO_ROTATION_MODES, DEFAULT_ROTATION_MODE,
)
from utils import now_hms

try:
    from fbchat_muqit import Client
    FBCHAT_AVAILABLE = True
except Exception as e:
    Client = None
    FBCHAT_AVAILABLE = False
    print(f"[warn] fbchat-muqit not available: {e}")


# ============================================================
# Single Bot Instance
# ============================================================
class BotInstance:
    def __init__(self, settings: dict):
        self.s = settings
        self.sid = settings["session_id"]
        self.status = "starting"
        self.logs = []
        self.loop = None
        self.client = None
        self.thread = None
        self.running_modules = {}
        self.locked_titles = {}
        self._cmd_queue = []
        self._stop_flag = False
        self.started_at = time.time()
        self._last_error = None
        self._photo_index = 0                       # NEW: for sequential rotation
        self._lock = threading.RLock()

        # Normalize rotation mode
        if self.s.get("rotation_mode") not in PHOTO_ROTATION_MODES:
            self.s["rotation_mode"] = DEFAULT_ROTATION_MODE

    # ---------- Logging ----------
    def log(self, msg):
        line = {"t": now_hms(), "msg": str(msg)}
        self.logs.append(line)
        if len(self.logs) > MAX_LOGS:
            self.logs = self.logs[-MAX_LOGS:]
        print(f"[{self.sid}] {msg}", flush=True)

    # ---------- Photo helpers ----------
    def _photos(self):
        """Return list of valid photo paths (files that exist)."""
        with self._lock:
            raw = list(self.s.get("photos") or [])
            # Backward compat with photo1/photo2
            if not raw:
                for k in ("photo1", "photo2"):
                    if self.s.get(k):
                        raw.append(self.s[k])
            return [p for p in raw if p and os.path.exists(p)]

    def _pick_photo(self):
        photos = self._photos()
        if not photos:
            return None
        mode = self.s.get("rotation_mode", DEFAULT_ROTATION_MODE)
        with self._lock:
            if mode == "sequential":
                p = photos[self._photo_index % len(photos)]
                self._photo_index += 1
                return p
            else:
                return random.choice(photos)

    def add_photos(self, new_paths):
        with self._lock:
            cur = list(self.s.get("photos") or [])
            cur.extend(new_paths)
            self.s["photos"] = cur
            self.log(f"📸 {len(new_paths)} photo(s) added, total={len(cur)}")

    def remove_photo(self, path):
        with self._lock:
            cur = list(self.s.get("photos") or [])
            if path in cur:
                cur.remove(path)
                self.s["photos"] = cur
                self.log(f"📸 photo removed: {os.path.basename(path)}")
                return True
            return False

    def set_rotation(self, mode):
        if mode in PHOTO_ROTATION_MODES:
            with self._lock:
                self.s["rotation_mode"] = mode
                self.log(f"📸 rotation = {mode}")
            return True
        return False

    # ---------- Lifecycle ----------
    def start(self):
        self.thread = threading.Thread(target=self._thread_main, daemon=True, name=f"bot-{self.sid}")
        self.thread.start()

    def _thread_main(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self._main())
        except Exception as e:
            self._last_error = str(e)
            self.log(f"FATAL: {e}\n{traceback.format_exc()}")
            self.status = "error"

    async def _main(self):
        if not FBCHAT_AVAILABLE:
            self.log("❌ fbchat-muqit install nahi hai")
            self.status = "error"
            return

        cookies = self.s.get("cookies") or {}
        if not cookies.get("c_user") or not cookies.get("xs"):
            self.log("❌ Cookies me c_user/xs missing")
            self.status = "error"
            return

        try:
            self.log("🔑 Login attempt...")
            self.client = Client(session_cookies=cookies)
            await self._start_client()
            self.status = "running"
            self.log("✅ Bot logged in successfully")
        except Exception as e:
            self._last_error = str(e)
            self.log(f"❌ Login fail: {e}")
            self.status = "error"
            return

        self._register_handlers()

        try:
            await asyncio.gather(self._listen_loop(), self._command_loop())
        except asyncio.CancelledError:
            self.log("⚠️ Cancelled")
        except Exception as e:
            self.log(f"❌ Loop crashed: {e}")
            self.status = "error"

    async def _start_client(self):
        try:
            if hasattr(self.client, "start") and asyncio.iscoroutinefunction(self.client.start):
                await self.client.start()
            elif hasattr(self.client, "start"):
                res = self.client.start()
                if asyncio.iscoroutine(res):
                    await res
        except Exception as e:
            self.log(f"start() note: {e}")

    def _register_handlers(self):
        try:
            client = self.client

            async def _on_title_change(*args, **kwargs):
                thread_id = kwargs.get("thread_id")
                new_title = kwargs.get("new_title")
                if thread_id is None and len(args) >= 4:
                    try:
                        new_title = args[2]
                        thread_id = args[3]
                    except Exception:
                        pass
                if thread_id in self.locked_titles:
                    locked = self.locked_titles[thread_id]
                    if new_title and new_title != locked:
                        await self._revert_title(thread_id, locked)

            if hasattr(client, "on_title_change"):
                client.on_title_change(_on_title_change)
            elif hasattr(client, "on"):
                try: client.on("title_change", _on_title_change)
                except Exception: pass

            async def _on_msg(message, **kwargs):
                try:
                    text = (getattr(message, "text", "") or "").strip()
                    if not text: return
                    prefix = self.s.get("prefix") or DEFAULT_PREFIX
                    if not text.startswith(prefix): return
                    author_id = str(getattr(message, "author_id", ""))
                    if author_id != str(self.s["uid"]): return
                    thread_id = getattr(message, "thread_id", None)
                    await self._handle_command(text[len(prefix):], thread_id)
                except Exception as e:
                    self.log(f"msg handler err: {e}")

            if hasattr(client, "on_message"):
                client.on_message(_on_msg)
            elif hasattr(client, "on"):
                try: client.on("message", _on_msg)
                except Exception: pass

            self.log("📡 Handlers registered")
        except Exception as e:
            self.log(f"Handler register fail: {e}")

    async def _listen_loop(self):
        try:
            self.log("👂 Listening...")
            if hasattr(self.client, "listen"):
                res = self.client.listen()
                if asyncio.iscoroutine(res):
                    await res
                else:
                    await asyncio.get_event_loop().run_in_executor(None, self.client.listen)
            elif hasattr(self.client, "run"):
                await asyncio.get_event_loop().run_in_executor(None, self.client.run)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            self.log(f"Listen stop: {e}")
            self.status = "error"

    async def _command_loop(self):
        while not self._stop_flag and self.status == "running":
            if self._cmd_queue:
                item = self._cmd_queue.pop(0)
                try:
                    await self._handle_command(item["cmd"], item.get("thread_id"))
                except Exception as e:
                    self.log(f"cmd fail: {e}")
            await asyncio.sleep(0.4)

    # ---------- Title ----------
    async def _revert_title(self, thread_id, locked_title):
        try:
            await self._change_title(thread_id, locked_title)
            self.log(f"🔒 Title revert: {locked_title}")
            await self._send_alert(thread_id, "⚠️ Group name change detect hua. Wapas lock kar diya.")
        except Exception as e:
            self.log(f"revert fail: {e}")

    async def _change_title(self, thread_id, title):
        if hasattr(self.client, "change_thread_title"):
            res = self.client.change_thread_title(thread_id, title)
            if asyncio.iscoroutine(res):
                await res
        else:
            raise RuntimeError("change_thread_title not available")

    # ---------- Alert with rotating photo ----------
    async def _send_alert(self, thread_id, extra=""):
        if not thread_id:
            return
        text = self.s.get("alert_text") or DEFAULT_ALERT_TEXT
        if extra:
            text = f"{text}\n{extra}"

        photo = self._pick_photo()
        if not photo:
            # No photos → text only
            try:
                res = self.client.send_message(thread_id, text)
                if asyncio.iscoroutine(res): await res
            except Exception as e:
                self.log(f"text alert fail: {e}")
            return

        try:
            self.log(f"📤 Sending alert with photo: {os.path.basename(photo)}")
            res = self.client.send_local_image(thread_id, photo, message=text)
            if asyncio.iscoroutine(res): await res
        except Exception as e:
            self.log(f"photo alert fail: {e} — fallback text")
            try:
                res = self.client.send_message(thread_id, text)
                if asyncio.iscoroutine(res): await res
            except Exception as e2:
                self.log(f"fallback fail: {e2}")

    # ---------- Command Handler ----------
    async def _handle_command(self, raw, thread_id=None):
        raw = (raw or "").strip()
        if not raw: return
        parts = raw.split(" ", 1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        self.log(f"→ cmd: {cmd} {arg}")

        if cmd == "locktitle":
            if not arg or not thread_id:
                await self._reply(thread_id, "Usage: locktitle <new name> (group me bhejo)")
                return
            self.locked_titles[thread_id] = arg
            try:
                await self._change_title(thread_id, arg)
                await self._reply(thread_id, f"✅ Locked: {arg}")
            except Exception as e:
                await self._reply(thread_id, f"❌ {e}")

        elif cmd == "unlocktitle":
            if thread_id:
                self.locked_titles.pop(thread_id, None)
                await self._reply(thread_id, "🔓 Unlocked")

        elif cmd == "run":
            if not arg:
                await self._reply(thread_id, "Usage: run np1"); return
            await self._run_module(arg.lower(), thread_id)

        elif cmd == "stop":
            if not arg:
                await self._reply(thread_id, "Usage: stop np1"); return
            await self._stop_module(arg.lower())

        elif cmd == "stopall":
            for name in list(self.running_modules.keys()):
                await self._stop_module(name)
            await self._reply(thread_id, "⏹️ All stopped")

        elif cmd == "list":
            files = [f[:-3] for f in os.listdir(MODULES_DIR) if f.endswith(".py")] if os.path.isdir(MODULES_DIR) else []
            running = [k for k, v in self.running_modules.items() if v]
            photos = len(self._photos())
            msg = (f"📦 Modules: {', '.join(files) or 'none'}\n"
                   f"▶️ Running: {', '.join(running) or 'none'}\n"
                   f"📸 Photos: {photos} (mode: {self.s.get('rotation_mode')})")
            await self._reply(thread_id, msg)

        elif cmd == "testalert":
            await self._send_alert(thread_id, "🧪 Test alert")

        elif cmd in ("start", "help", "status"):
            active = len([v for v in self.running_modules.values() if v])
            msg = (
                "👑 RK RAJA XWD 👑\n🟢 ONLINE\n"
                f"🔒 Locks: {len(self.locked_titles)}\n"
                f"⚙️ Modules: {active}\n"
                f"📸 Photos: {len(self._photos())} ({self.s.get('rotation_mode')})\n"
                "━━━━━━━━━━━━\n"
                "locktitle <name>\nunlocktitle\n"
                "run np1 / stop np1 / stopall\n"
                "list / testalert"
            )
            await self._reply(thread_id, msg)
        else:
            await self._reply(thread_id, f"❓ Unknown: {cmd}")

    async def _reply(self, thread_id, text):
        if not thread_id:
            self.log(f"→ {text}"); return
        try:
            res = self.client.send_message(thread_id, text)
            if asyncio.iscoroutine(res): await res
        except Exception as e:
            self.log(f"reply fail: {e}")

    # ---------- Modules ----------
    async def _run_module(self, name, thread_id):
        if not name: return
        path = os.path.join(MODULES_DIR, f"{name}.py")
        if not os.path.exists(path):
            await self._reply(thread_id, f"❌ {name} not found"); return
        if self.running_modules.get(name):
            await self._reply(thread_id, f"⚠️ {name} already running"); return
        try:
            spec = importlib.util.spec_from_file_location(f"mod_{name}_{self.sid}", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            if not hasattr(mod, "start"):
                await self._reply(thread_id, f"❌ {name} me start() nahi"); return
            task = asyncio.create_task(mod.start(self.client, thread_id, self.log))
            self.running_modules[name] = task
            self.log(f"▶️ {name} started")
            await self._reply(thread_id, f"▶️ {name} started")
        except Exception as e:
            self.log(f"module run fail: {e}")
            await self._reply(thread_id, f"❌ {e}")

    async def _stop_module(self, name):
        task = self.running_modules.get(name)
        if task:
            try: task.cancel()
            except Exception: pass
            self.running_modules[name] = None
            self.log(f"⏹️ {name} stopped")
        else:
            self.log(f"⚠️ {name} not running")

    # ---------- External API ----------
    def enqueue(self, cmd, thread_id=None):
        self._cmd_queue.append({"cmd": cmd, "thread_id": thread_id})

    def stop(self):
        self._stop_flag = True
        for t in list(self.running_modules.values()):
            if t:
                try: t.cancel()
                except Exception: pass
        self.running_modules.clear()
        try:
            if self.client and hasattr(self.client, "stop"):
                if asyncio.iscoroutinefunction(self.client.stop):
                    if self.loop:
                        asyncio.run_coroutine_threadsafe(self.client.stop(), self.loop)
                else:
                    self.client.stop()
        except Exception as e:
            self.log(f"stop err: {e}")
        self.status = "stopped"

    def status_dict(self):
        photos = self._photos()
        return {
            "session_id": self.sid,
            "status": self.status,
            "uid": self.s.get("uid"),
            "prefix": self.s.get("prefix"),
            "alert_text": self.s.get("alert_text"),
            "locks": len(self.locked_titles),
            "modules_running": [k for k, v in self.running_modules.items() if v],
            "logs": self.logs[-60:],
            "uptime": int(time.time() - self.started_at),
            "last_error": self._last_error,
            # NEW photo info
            "photos_count": len(photos),
            "photos": [os.path.basename(p) for p in photos],
            "rotation_mode": self.s.get("rotation_mode", DEFAULT_ROTATION_MODE),
            "photo_index": self._photo_index,
        }


# ============================================================
# Multi-Bot Manager
# ============================================================
class BotManager:
    def __init__(self):
        self.instances = {}
        self.lock = threading.RLock()

    def start(self, settings: dict) -> bool:
        with self.lock:
            if len(self.instances) >= MAX_BOTS_PER_INSTANCE:
                return False
            sid = settings["session_id"]
            if sid in self.instances:
                return False
            inst = BotInstance(settings)
            self.instances[sid] = inst
            inst.start()
            return True

    def stop(self, sid: str) -> bool:
        with self.lock:
            inst = self.instances.get(sid)
            if not inst: return False
            try: inst.stop()
            except Exception: pass
            del self.instances[sid]
            return True

    def get(self, sid: str):
        return self.instances.get(sid)

    def status(self, sid: str) -> dict:
        inst = self.instances.get(sid)
        if not inst:
            return {"error": "not_found"}
        return inst.status_dict()

    def send_command(self, sid: str, cmd: str, thread_id=None) -> bool:
        inst = self.instances.get(sid)
        if not inst: return False
        inst.enqueue(cmd, thread_id)
        return True

    def list_all(self):
        return [inst.status_dict() for inst in self.instances.values()]

    def has(self, sid: str) -> bool:
        return sid in self.instances


bot_manager = BotManager()
