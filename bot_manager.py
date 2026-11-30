# bot_manager.py
import os, json, random, time, asyncio, importlib.util, threading, traceback
from config import (MODULES_DIR, SESSIONS_DIR, MAX_BOTS_PER_INSTANCE, MAX_LOGS,
                    DEFAULT_ALERT_TEXT, DEFAULT_PREFIX, PHOTO_ROTATION_MODES,
                    DEFAULT_ROTATION_MODE)
from utils import now_hms, normalize_cookies, cookies_to_c3c_list

try:
    from fbchat_muqit import Client, ThreadType
    FBCHAT_AVAILABLE = True
    print("[bot_manager] fbchat-muqit loaded OK", flush=True)
except Exception as e:
    Client = None
    ThreadType = None
    FBCHAT_AVAILABLE = False
    print(f"[bot_manager] fbchat-muqit NOT available: {e}", flush=True)


class BotInstance:
    def __init__(self, settings):
        self.s = settings
        self.sid = settings["session_id"]
        self.status = "starting"
        self.logs = []
        self.loop = None
        self.client = None
        self.thread = None
        self.running_modules = {}
        self.locked_titles = {}
        self.locked_nicknames = {}
        self._cmd_queue = []
        self._stop_flag = False
        self.started_at = time.time()
        self._last_error = None
        self._photo_index = 0
        self._lock = threading.RLock()
        if self.s.get("rotation_mode") not in PHOTO_ROTATION_MODES:
            self.s["rotation_mode"] = DEFAULT_ROTATION_MODE

    def log(self, msg):
        line = {"t": now_hms(), "msg": str(msg)}
        self.logs.append(line)
        if len(self.logs) > MAX_LOGS:
            self.logs = self.logs[-MAX_LOGS:]
        try:
            print(f"[{self.sid}] {msg}", flush=True)
        except Exception:
            pass

    def _photos(self):
        with self._lock:
            return [p for p in (self.s.get("photos") or []) if p and os.path.exists(p)]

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
            return random.choice(photos)

    def add_photos(self, new_paths):
        with self._lock:
            cur = list(self.s.get("photos") or [])
            cur.extend(new_paths)
            self.s["photos"] = cur

    def remove_photo(self, path):
        with self._lock:
            cur = list(self.s.get("photos") or [])
            if path in cur:
                cur.remove(path)
                self.s["photos"] = cur
                return True
            return False

    def set_rotation(self, mode):
        if mode in PHOTO_ROTATION_MODES:
            with self._lock:
                self.s["rotation_mode"] = mode
            return True
        return False

    def start(self):
        self.thread = threading.Thread(target=self._thread_main, daemon=True, name=f"bot-{self.sid}")
        self.thread.start()

    def _thread_main(self):
        try:
            self.loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self.loop)
            self.loop.run_until_complete(self._main())
        except Exception as e:
            self._last_error = str(e)
            self.log(f"FATAL: {e}")
            self.log(traceback.format_exc())
            self.status = "error"

    async def _main(self):
        if not FBCHAT_AVAILABLE:
            self.log("❌ fbchat-muqit install nahi hai")
            self.status = "error"
            return
        cookies = normalize_cookies(self.s.get("cookies"))
        if not cookies:
            self.log("❌ Cookies invalid (c_user & xs missing)")
            self.status = "error"
            return
        try:
            c3c_list = cookies_to_c3c_list(cookies)
            cookie_file = os.path.join(SESSIONS_DIR, f"{self.sid}_cookies.json")
            with open(cookie_file, "w") as f:
                json.dump(c3c_list, f)
            self.log(f"🔑 Cookie file ready ({len(c3c_list)} entries)")
        except Exception as e:
            self.log(f"❌ Cookie write fail: {e}")
            self.status = "error"
            return
        login_ok = False
        try:
            self.log("🔑 Login attempt (startSession)...")
            self.client = await Client.startSession(cookie_file)
            if await self.client.isLoggedIn():
                login_ok = True
                self.status = "running"
                self.log(f"✅ Logged in as UID {self.client.uid}")
        except Exception as e:
            self.log(f"startSession fail: {e}")
        if not login_ok:
            try:
                self.client = Client(cookies_file_path=cookie_file)
                if hasattr(self.client, "isLoggedIn") and await self.client.isLoggedIn():
                    login_ok = True
                    self.status = "running"
                    self.log(f"✅ Logged in (fallback) UID {self.client.uid}")
            except Exception as e:
                self.log(f"fallback fail: {e}")
        if not login_ok:
            self.log("❌ Login fail — fresh cookies chahiye")
            self.status = "error"
            return
        self._register_handlers()
        try:
            await asyncio.gather(self._listen_loop(), self._command_loop())
        except asyncio.CancelledError:
            pass
        except Exception as e:
            self.log(f"❌ Loop crash: {e}")
            self.status = "error"

    def _register_handlers(self):
        try:
            client = self.client

            async def _on_title_change(mid=None, author_id=None, new_title=None, thread_id=None, **kw):
                if thread_id in self.locked_titles and new_title != self.locked_titles[thread_id]:
                    try:
                        await client.changeThreadTitle(self.locked_titles[thread_id], thread_id, ThreadType.GROUP)
                        await self._send_alert(thread_id, "⚠️ Group name change revert kiya.")
                    except Exception as e:
                        self.log(f"title revert fail: {e}")
            if hasattr(client, "onTitleChange"):
                client.onTitleChange = _on_title_change

            async def _on_nick_change(mid=None, author_id=None, changed_for=None, new_nickname=None, thread_id=None, **kw):
                if not thread_id or not changed_for:
                    return
                locks = self.locked_nicknames.get(thread_id, {})
                if str(changed_for) in locks and (new_nickname or "") != locks[str(changed_for)]:
                    try:
                        await client.changeNickname(locks[str(changed_for)], changed_for, thread_id, ThreadType.GROUP)
                        await self._send_alert(thread_id, "⚠️ Nickname change revert kiya.")
                    except Exception as e:
                        self.log(f"nick revert fail: {e}")
            if hasattr(client, "onNicknameChange"):
                client.onNicknameChange = _on_nick_change

            async def _on_people_added(added_ids=None, author_id=None, thread_id=None, **kw):
                if not added_ids or not thread_id:
                    return
                try:
                    if self.client.uid in added_ids:
                        prefix = self.s.get("prefix") or DEFAULT_PREFIX
                        msg = (f"🤖 **RK RAJA XWD — LIVE** 🤖\n\n"
                               f"✅ Bot group me active hai!\n\n"
                               f"📟 Prefix: `{prefix}`\n"
                               f"📖 Full guide: `{prefix}help`")
                        await client.sendMessage(msg, thread_id, ThreadType.GROUP)
                        self.log(f"✅ Live message sent")
                except Exception as e:
                    self.log(f"live msg fail: {e}")
            if hasattr(client, "onPeopleAdded"):
                client.onPeopleAdded = _on_people_added

            async def _on_msg(message, **kwargs):
                try:
                    text = (getattr(message, "text", "") or "").strip()
                    if not text:
                        return
                    prefix = self.s.get("prefix") or DEFAULT_PREFIX
                    if not text.startswith(prefix):
                        return
                    if str(getattr(message, "author_id", "")) != str(self.s["uid"]):
                        return
                    await self._handle_command(text[len(prefix):],
                        getattr(message, "thread_id", None),
                        getattr(message, "reply_to_id", None))
                except Exception as e:
                    self.log(f"msg handler err: {e}")
            if hasattr(client, "onMessage"):
                client.onMessage = _on_msg

            self.log("📡 Handlers registered")
        except Exception as e:
            self.log(f"Handler register fail: {e}")

    async def _listen_loop(self):
        try:
            if hasattr(self.client, "listen"):
                await self.client.listen()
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

    async def _send_alert(self, thread_id, extra=""):
        if not thread_id:
            return
        text = self.s.get("alert_text") or DEFAULT_ALERT_TEXT
        if extra:
            text = f"{text}\n{extra}"
        photo = self._pick_photo()
        try:
            if photo:
                with open(photo, "rb") as f:
                    await self.client.sendLocalImage(f, message=text, thread_id=thread_id, thread_type=ThreadType.GROUP)
            else:
                await self.client.sendMessage(text, thread_id, ThreadType.GROUP)
        except Exception as e:
            self.log(f"alert fail: {e}")

    async def _handle_command(self, raw, thread_id=None, reply_to_id=None):
        raw = (raw or "").strip()
        if not raw:
            return
        parts = raw.split(" ", 1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""
        prefix = self.s.get("prefix") or DEFAULT_PREFIX

        if cmd in ("help", "h"):
            await self._reply(thread_id, self._help_text(prefix))
        elif cmd in ("start", "status"):
            active = len([v for v in self.running_modules.values() if v])
            msg = (f"👑 RK RAJA XWD 👑\n🟢 ONLINE\n━━━━━━━━━━━━━━\n"
                   f"🔒 Title locks: {len(self.locked_titles)}\n"
                   f"👤 Nick locks: {sum(len(v) for v in self.locked_nicknames.values())}\n"
                   f"⚙️ Modules: {active}\n"
                   f"📸 Photos: {len(self._photos())}\n"
                   f"━━━━━━━━━━━━━━\n`{prefix}help` for guide")
            await self._reply(thread_id, msg)
        elif cmd == "locktitle":
            if not arg or not thread_id:
                await self._reply(thread_id, f"Usage: {prefix}locktitle <name>")
                return
            self.locked_titles[thread_id] = arg
            try:
                await self.client.changeThreadTitle(arg, thread_id, ThreadType.GROUP)
                await self._reply(thread_id, f"✅ Locked: {arg}")
            except Exception as e:
                await self._reply(thread_id, f"❌ {e}")
        elif cmd == "unlocktitle":
            if thread_id:
                self.locked_titles.pop(thread_id, None)
                await self._reply(thread_id, "🔓 Unlocked")
        elif cmd == "nicklock":
            if not arg or not thread_id or not reply_to_id:
                await self._reply(thread_id, f"Reply kisi msg par, phir `{prefix}nicklock <name>`")
                return
            try:
                target = (await self.client.fetchMessageInfo(reply_to_id)).author_id
            except Exception as e:
                await self._reply(thread_id, f"❌ {e}")
                return
            self.locked_nicknames.setdefault(thread_id, {})[str(target)] = arg
            try:
                await self.client.changeNickname(arg, target, thread_id, ThreadType.GROUP)
                await self._reply(thread_id, f"✅ Nick lock: {arg}")
            except Exception as e:
                await self._reply(thread_id, f"❌ {e}")
        elif cmd == "nickunlock":
            if not thread_id or not reply_to_id:
                await self._reply(thread_id, "Reply karke likho `nickunlock`")
                return
            try:
                target = str((await self.client.fetchMessageInfo(reply_to_id)).author_id)
            except Exception as e:
                await self._reply(thread_id, f"❌ {e}")
                return
            self.locked_nicknames.get(thread_id, {}).pop(target, None)
            await self._reply(thread_id, "🔓 Nick unlock")
        elif cmd == "run":
            if not arg:
                await self._reply(thread_id, f"Usage: {prefix}run np1")
                return
            await self._run_module(arg.lower(), thread_id)
        elif cmd == "stop":
            if not arg:
                await self._reply(thread_id, f"Usage: {prefix}stop np1")
                return
            await self._stop_module(arg.lower(), thread_id)
        elif cmd == "stopall":
            for n in list(self.running_modules.keys()):
                await self._stop_module(n, thread_id, quiet=True)
            await self._reply(thread_id, "⏹️ All stopped")
        elif cmd == "list":
            files = []
            if os.path.isdir(MODULES_DIR):
                files = [f[:-3] for f in os.listdir(MODULES_DIR) if f.endswith(".py")]
            running = [k for k, v in self.running_modules.items() if v]
            await self._reply(thread_id, f"📦 Available: {', '.join(files) or 'none'}\n▶️ Running: {', '.join(running) or 'none'}")
        elif cmd == "testalert":
            await self._send_alert(thread_id, "🧪 Test alert")
        else:
            await self._reply(thread_id, f"❓ Unknown: {cmd}\n`{prefix}help`")

    def _help_text(self, prefix):
        return (f"👑 **RK RAJA XWD — GUIDE** 👑\n━━━━━━━━━━━━━━━━━━\n\n"
                f"🔒 `{prefix}locktitle <name>` / `{prefix}unlocktitle`\n"
                f"👤 `{prefix}nicklock <name>` (reply) / `{prefix}nickunlock` (reply)\n"
                f"⚙️ `{prefix}run np1` / `{prefix}stop np1` / `{prefix}stopall` / `{prefix}list`\n"
                f"📸 `{prefix}testalert`\n"
                f"📊 `{prefix}status` / `{prefix}help`")

    async def _reply(self, thread_id, text):
        if not thread_id:
            self.log(f"→ {text}")
            return
        try:
            await self.client.sendMessage(text, thread_id, ThreadType.GROUP)
        except Exception as e:
            self.log(f"reply fail: {e}")

    async def _run_module(self, name, thread_id):
        path = os.path.join(MODULES_DIR, f"{name}.py")
        if not os.path.exists(path):
            await self._reply(thread_id, f"❌ {name} not found")
            return
        if self.running_modules.get(name):
            await self._reply(thread_id, f"⚠️ {name} already running")
            return
        try:
            spec = importlib.util.spec_from_file_location(f"mod_{name}_{self.sid}", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            if not hasattr(mod, "start"):
                await self._reply(thread_id, f"❌ {name} no start()")
                return
            task = asyncio.create_task(mod.start(self.client, thread_id, self.log))
            self.running_modules[name] = task
            await self._reply(thread_id, f"▶️ {name} started")
        except Exception as e:
            await self._reply(thread_id, f"❌ {e}")

    async def _stop_module(self, name, thread_id=None, quiet=False):
        task = self.running_modules.get(name)
        if task:
            task.cancel()
            self.running_modules[name] = None
            if not quiet:
                await self._reply(thread_id, f"⏹️ {name} stopped")

    def enqueue(self, cmd, thread_id=None):
        self._cmd_queue.append({"cmd": cmd, "thread_id": thread_id})

    def stop(self):
        self._stop_flag = True
        for t in list(self.running_modules.values()):
            if t:
                t.cancel()
        self.running_modules.clear()
        self.status = "stopped"

    def status_dict(self):
        photos = self._photos()
        return {"session_id": self.sid, "status": self.status, "uid": self.s.get("uid"),
                "prefix": self.s.get("prefix"), "alert_text": self.s.get("alert_text"),
                "locks": len(self.locked_titles),
                "nickname_locks": sum(len(v) for v in self.locked_nicknames.values()),
                "modules_running": [k for k, v in self.running_modules.items() if v],
                "logs": self.logs[-60:], "uptime": int(time.time() - self.started_at),
                "last_error": self._last_error, "photos_count": len(photos),
                "photos": [os.path.basename(p) for p in photos],
                "rotation_mode": self.s.get("rotation_mode", DEFAULT_ROTATION_MODE)}


class BotManager:
    def __init__(self):
        self.instances = {}
        self.lock = threading.RLock()

    def start(self, settings):
        with self.lock:
            if len(self.instances) >= MAX_BOTS_PER_INSTANCE or settings["session_id"] in self.instances:
                return False
            inst = BotInstance(settings)
            self.instances[settings["session_id"]] = inst
            inst.start()
            return True

    def stop(self, sid):
        with self.lock:
            inst = self.instances.pop(sid, None)
            if inst:
                inst.stop()
                return True
            return False

    def get(self, sid):
        return self.instances.get(sid)

    def status(self, sid):
        inst = self.instances.get(sid)
        return inst.status_dict() if inst else {"error": "not_found"}

    def send_command(self, sid, cmd, thread_id=None):
        inst = self.instances.get(sid)
        if inst:
            inst.enqueue(cmd, thread_id)
            return True
        return False

    def list_all(self):
        return [i.status_dict() for i in self.instances.values()]

    def has(self, sid):
        return sid in self.instances


bot_manager = BotManager()
