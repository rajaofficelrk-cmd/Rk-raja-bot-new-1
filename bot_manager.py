# bot_manager.py
import os, json, random, time, asyncio, importlib.util, threading, traceback
from config import (
    MODULES_DIR, SESSIONS_DIR, MAX_BOTS_PER_INSTANCE, MAX_LOGS,
    DEFAULT_ALERT_TEXT, DEFAULT_PREFIX,
    PHOTO_ROTATION_MODES, DEFAULT_ROTATION_MODE,
)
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
        self.locked_titles = {}          # {thread_id: title}
        self.locked_nicknames = {}       # {thread_id: {user_id: nickname}}
        self._cmd_queue = []
        self._stop_flag = False
        self.started_at = time.time()
        self._last_error = None
        self._photo_index = 0
        self._lock = threading.RLock()

        if self.s.get("rotation_mode") not in PHOTO_ROTATION_MODES:
            self.s["rotation_mode"] = DEFAULT_ROTATION_MODE

    # ---------------- Logging ----------------
    def log(self, msg):
        line = {"t": now_hms(), "msg": str(msg)}
        self.logs.append(line)
        if len(self.logs) > MAX_LOGS:
            self.logs = self.logs[-MAX_LOGS:]
        try:
            print(f"[{self.sid}] {msg}", flush=True)
        except Exception:
            pass

    # ---------------- Photos ----------------
    def _photos(self):
        with self._lock:
            raw = list(self.s.get("photos") or [])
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
            return random.choice(photos)

    def add_photos(self, new_paths):
        with self._lock:
            cur = list(self.s.get("photos") or [])
            cur.extend(new_paths)
            self.s["photos"] = cur
            self.log(f"📸 {len(new_paths)} added, total={len(cur)}")

    def remove_photo(self, path):
        with self._lock:
            cur = list(self.s.get("photos") or [])
            if path in cur:
                cur.remove(path)
                self.s["photos"] = cur
                self.log(f"📸 removed: {os.path.basename(path)}")
                return True
            return False

    def set_rotation(self, mode):
        if mode in PHOTO_ROTATION_MODES:
            with self._lock:
                self.s["rotation_mode"] = mode
            return True
        return False

    # ---------------- Lifecycle ----------------
    def start(self):
        self.thread = threading.Thread(target=self._thread_main, daemon=True,
                                       name=f"bot-{self.sid}")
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

        # Write cookies file (fbchat-muqit needs file path)
        try:
            c3c_list = cookies_to_c3c_list(cookies)
            cookie_file = os.path.join(SESSIONS_DIR, f"{self.sid}_cookies.json")
            with open(cookie_file, "w") as f:
                json.dump(c3c_list, f)
            self.log(f"🔑 Cookie file written ({len(c3c_list)} entries)")
        except Exception as e:
            self.log(f"❌ Cookie file write fail: {e}")
            self.status = "error"
            return

        # Login
        try:
            self.log("🔑 Login attempt...")
            self.client = await Client.startSession(cookie_file)
            logged = await self.client.isLoggedIn()
            if not logged:
                self.log("❌ isLoggedIn returned False")
                self.status = "error"
                return
            self.status = "running"
            self.log(f"✅ Logged in as UID {self.client.uid}")
        except Exception as e:
            self._last_error = str(e)
            self.log(f"❌ Login fail: {e}")
            self.log(traceback.format_exc())
            self.status = "error"
            return

        self._register_handlers()

        try:
            await asyncio.gather(self._listen_loop(), self._command_loop())
        except asyncio.CancelledError:
            pass
        except Exception as e:
            self.log(f"❌ Loop crashed: {e}")
            self.status = "error"

    # ---------------- Handlers ----------------
    def _register_handlers(self):
        try:
            client = self.client

            # ---- Group Title Change ----
            async def _on_title_change(mid=None, author_id=None, new_title=None,
                                       thread_id=None, **kw):
                if thread_id in self.locked_titles:
                    locked = self.locked_titles[thread_id]
                    if new_title and new_title != locked:
                        try:
                            await client.changeThreadTitle(locked, thread_id, ThreadType.GROUP)
                            self.log(f"🔒 Title revert → {locked}")
                            await self._send_alert(thread_id,
                                "⚠️ Group name change detect hua. Wapas lock kar diya.")
                        except Exception as e:
                            self.log(f"title revert fail: {e}")

            if hasattr(client, "onTitleChange"):
                client.onTitleChange = _on_title_change
            elif hasattr(client, "event"):
                try: client.event(_on_title_change)
                except Exception: pass

            # ---- Nickname Change Monitor ----
            async def _on_nickname_change(mid=None, author_id=None, changed_for=None,
                                          new_nickname=None, thread_id=None, **kw):
                if not thread_id or not changed_for:
                    return
                locks = self.locked_nicknames.get(thread_id)
                if not locks:
                    return
                if str(changed_for) not in locks:
                    return
                locked_nick = locks[str(changed_for)]
                if (new_nickname or "") != locked_nick:
                    try:
                        await client.changeNickname(locked_nick, changed_for,
                                                    thread_id, ThreadType.GROUP)
                        self.log(f"🔒 Nickname revert for {changed_for}")
                        await self._send_alert(thread_id,
                            "⚠️ Nickname change detect hua. Wapas lock kar diya.")
                    except Exception as e:
                        self.log(f"nick revert fail: {e}")

            if hasattr(client, "onNicknameChange"):
                client.onNicknameChange = _on_nickname_change
            elif hasattr(client, "event"):
                try: client.event(_on_nickname_change)
                except Exception: pass

            # ---- Bot group me add hone par ----
            async def _on_people_added(added_ids=None, author_id=None,
                                       thread_id=None, **kw):
                if not added_ids or not thread_id:
                    return
                try:
                    if self.client.uid in added_ids:
                        prefix = self.s.get("prefix") or DEFAULT_PREFIX
                        msg = (
                            "🤖 **RK RAJA XWD — LIVE** 🤖\n\n"
                            "✅ Bot group me active hai!\n\n"
                            f"📟 Prefix: `{prefix}`\n"
                            f"📖 Full guide: `{prefix}help`\n\n"
                            "Type karo group me aur saare commands use karo 🔥"
                        )
                        await client.sendMessage(msg, thread_id, ThreadType.GROUP)
                        self.log(f"✅ Live message sent to {thread_id}")
                except Exception as e:
                    self.log(f"live msg fail: {e}")

            if hasattr(client, "onPeopleAdded"):
                client.onPeopleAdded = _on_people_added
            elif hasattr(client, "on_people_added"):
                client.on_people_added = _on_people_added
            elif hasattr(client, "event"):
                try: client.event(_on_people_added)
                except Exception: pass

            # ---- Message Commands ----
            async def _on_msg(message, **kwargs):
                try:
                    text = (getattr(message, "text", "") or "").strip()
                    if not text:
                        return
                    prefix = self.s.get("prefix") or DEFAULT_PREFIX
                    if not text.startswith(prefix):
                        return
                    author_id = str(getattr(message, "author_id", ""))
                    if author_id != str(self.s["uid"]):
                        return
                    thread_id = getattr(message, "thread_id", None)
                    reply_to = getattr(message, "reply_to_id", None)
                    await self._handle_command(text[len(prefix):], thread_id, reply_to)
                except Exception as e:
                    self.log(f"msg handler err: {e}")

            if hasattr(client, "onMessage"):
                client.onMessage = _on_msg
            elif hasattr(client, "event"):
                try: client.event(_on_msg)
                except Exception: pass

            self.log("📡 Handlers registered")
        except Exception as e:
            self.log(f"Handler register fail: {e}")

    async def _listen_loop(self):
        try:
            self.log("👂 Listening...")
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

    # ---------------- Alerts ----------------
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
                    await self.client.sendLocalImage(
                        f, message=text, thread_id=thread_id, thread_type=ThreadType.GROUP
                    )
                self.log(f"📤 Alert+photo sent: {os.path.basename(photo)}")
            else:
                await self.client.sendMessage(text, thread_id, ThreadType.GROUP)
                self.log("📤 Alert text sent")
        except Exception as e:
            self.log(f"alert fail: {e}")

    # ---------------- Command Handler ----------------
    async def _handle_command(self, raw, thread_id=None, reply_to_id=None):
        raw = (raw or "").strip()
        if not raw:
            return
        parts = raw.split(" ", 1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        self.log(f"→ cmd: {cmd} {arg}")

        prefix = self.s.get("prefix") or DEFAULT_PREFIX

        # ---- HELP ----
        if cmd in ("help", "h"):
            await self._reply(thread_id, self._help_text(prefix))

        # ---- STATUS ----
        elif cmd in ("start", "status"):
            active = len([v for v in self.running_modules.values() if v])
            msg = (
                "👑 RK RAJA XWD — STATUS 👑\n"
                "🟢 ONLINE\n"
                "━━━━━━━━━━━━━━\n"
                f"🔒 Group name locks: {len(self.locked_titles)}\n"
                f"👤 Nickname locks: {sum(len(v) for v in self.locked_nicknames.values())}\n"
                f"⚙️ Modules running: {active}\n"
                f"📸 Photos: {len(self._photos())} ({self.s.get('rotation_mode')})\n"
                "━━━━━━━━━━━━━━\n"
                f"Type `{prefix}help` for full guide"
            )
            await self._reply(thread_id, msg)

        # ---- LOCK GROUP TITLE ----
        elif cmd == "locktitle":
            if not arg or not thread_id:
                await self._reply(thread_id, f"Usage: {prefix}locktitle <new name>")
                return
            self.locked_titles[thread_id] = arg
            try:
                await self.client.changeThreadTitle(arg, thread_id, ThreadType.GROUP)
                await self._reply(thread_id, f"✅ Group name lock ho gaya: {arg}")
            except Exception as e:
                await self._reply(thread_id, f"❌ {e}")

        elif cmd == "unlocktitle":
            if thread_id:
                self.locked_titles.pop(thread_id, None)
                await self._reply(thread_id, "🔓 Group name unlock ho gaya")

        # ---- NICKNAME LOCK (reply-based) ----
        elif cmd == "nicklock":
            if not arg or not thread_id or not reply_to_id:
                await self._reply(thread_id,
                    f"Usage: kisi member ke message par **reply** karo, phir likho\n"
                    f"`{prefix}nicklock <nickname>`")
                return
            # Get target user id from replied message
            try:
                target_msg = await self.client.fetchMessageInfo(reply_to_id)
                target_user = target_msg.author_id
            except Exception as e:
                await self._reply(thread_id, f"❌ Reply user detect fail: {e}")
                return

            if thread_id not in self.locked_nicknames:
                self.locked_nicknames[thread_id] = {}
            self.locked_nicknames[thread_id][str(target_user)] = arg

            try:
                await self.client.changeNickname(arg, target_user, thread_id, ThreadType.GROUP)
                await self._reply(thread_id, f"✅ Nickname lock: **{arg}** (user {target_user})")
            except Exception as e:
                await self._reply(thread_id, f"❌ {e}")

        elif cmd == "nickunlock":
            if not thread_id or not reply_to_id:
                await self._reply(thread_id,
                    f"Usage: kisi member ke message par reply karo, phir `{prefix}nickunlock`")
                return
            try:
                target_msg = await self.client.fetchMessageInfo(reply_to_id)
                target_user = str(target_msg.author_id)
            except Exception as e:
                await self._reply(thread_id, f"❌ {e}")
                return
            locks = self.locked_nicknames.get(thread_id, {})
            if target_user in locks:
                del locks[target_user]
                await self._reply(thread_id, f"🔓 Nickname unlock: user {target_user}")
            else:
                await self._reply(thread_id, "⚠️ Is user ka koi lock nahi hai")

        # ---- MODULES ----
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
            for name in list(self.running_modules.keys()):
                await self._stop_module(name, thread_id, quiet=True)
            await self._reply(thread_id, "⏹️ Saare modules band ho gaye")

        elif cmd == "list":
            files = []
            if os.path.isdir(MODULES_DIR):
                files = [f[:-3] for f in os.listdir(MODULES_DIR) if f.endswith(".py")]
            running = [k for k, v in self.running_modules.items() if v]
            msg = (
                "📦 AVAILABLE MODULES\n"
                f"{', '.join(files) or 'none'}\n\n"
                "▶️ RUNNING\n"
                f"{', '.join(running) or 'none'}"
            )
            await self._reply(thread_id, msg)

        elif cmd == "testalert":
            await self._send_alert(thread_id, "🧪 Test alert — yeh sample hai")

        else:
            await self._reply(thread_id,
                f"❓ Unknown command: `{cmd}`\n"
                f"Type `{prefix}help` for list")

    # ---------------- Help Text ----------------
    def _help_text(self, prefix):
        return (
            "👑 **RK RAJA XWD — FULL GUIDE** 👑\n"
            "━━━━━━━━━━━━━━━━━━\n\n"

            "🔒 **GROUP NAME LOCK**\n"
            f"  `{prefix}locktitle <naam>`\n"
            f"  `{prefix}unlocktitle`\n"
            "  → Group ka naam lock hoga\n"
            "  → Koi change karega to bot revert karega + photo alert bhejega\n\n"

            "👤 **NICKNAME LOCK**\n"
            f"  `{prefix}nicklock <naam>` (kisi ke msg par reply karke)\n"
            f"  `{prefix}nickunlock` (reply karke)\n"
            "  → Member ka nickname lock\n"
            "  → Change hone par bot wapas set karega\n\n"

            "⚙️ **NP MODULES (Spam)**\n"
            f"  `{prefix}run np1` — start\n"
            f"  `{prefix}stop np1` — stop\n"
            f"  `{prefix}stopall` — sab stop\n"
            f"  `{prefix}list` — available + running\n\n"

            "📸 **PHOTOS & ALERTS**\n"
            "  Photos dashboard se upload hoti hain\n"
            f"  `{prefix}testalert` — test alert bhejo\n"
            "  → Har alert par ek photo rotate hogi\n"
            "  → Random ya Sequential mode dashboard se\n\n"

            "📊 **STATUS**\n"
            f"  `{prefix}status` — bot ka full status\n"
            f"  `{prefix}help` — ye guide\n\n"

            "━━━━━━━━━━━━━━━━━━\n"
            "💡 **Messenger Tips:**\n"
            "• Group name change = Group info → Edit → Name\n"
            "• Nickname change = member profile → Set nickname\n"
            "• Bot **auto detect** karega aur revert karega\n"
            "• Commands sirf **Admin** use kar sakta hai\n\n"
            "🔥 **Bot Live Hai — Full Control Ready** 🔥"
        )

    async def _reply(self, thread_id, text):
        if not thread_id:
            self.log(f"→ {text}")
            return
        try:
            await self.client.sendMessage(text, thread_id, ThreadType.GROUP)
        except Exception as e:
            self.log(f"reply fail: {e}")

    # ---------------- Modules ----------------
    async def _run_module(self, name, thread_id):
        if not name:
            return
        path = os.path.join(MODULES_DIR, f"{name}.py")
        if not os.path.exists(path):
            await self._reply(thread_id, f"❌ Module `{name}` nahi mila")
            return
        if self.running_modules.get(name):
            await self._reply(thread_id, f"⚠️ `{name}` already running")
            return
        try:
            spec = importlib.util.spec_from_file_location(f"mod_{name}_{self.sid}", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            if not hasattr(mod, "start"):
                await self._reply(thread_id, f"❌ `{name}` me `start()` function nahi")
                return
            task = asyncio.create_task(mod.start(self.client, thread_id, self.log))
            self.running_modules[name] = task
            self.log(f"▶️ {name} started")
            await self._reply(thread_id, f"▶️ `{name}` start ho gaya")
        except Exception as e:
            self.log(f"module run fail: {e}")
            await self._reply(thread_id, f"❌ {e}")

    async def _stop_module(self, name, thread_id=None, quiet=False):
        task = self.running_modules.get(name)
        if task:
            try:
                task.cancel()
            except Exception:
                pass
            self.running_modules[name] = None
            self.log(f"⏹️ {name} stopped")
            if not quiet:
                await self._reply(thread_id, f"⏹️ `{name}` band ho gaya")
        else:
            if not quiet:
                await self._reply(thread_id, f"⚠️ `{name}` chal nahi raha")

    # ---------------- External API ----------------
    def enqueue(self, cmd, thread_id=None):
        self._cmd_queue.append({"cmd": cmd, "thread_id": thread_id})

    def stop(self):
        self._stop_flag = True
        for t in list(self.running_modules.values()):
            if t:
                try:
                    t.cancel()
                except Exception:
                    pass
        self.running_modules.clear()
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
            "nickname_locks": sum(len(v) for v in self.locked_nicknames.values()),
            "modules_running": [k for k, v in self.running_modules.items() if v],
            "logs": self.logs[-60:],
            "uptime": int(time.time() - self.started_at),
            "last_error": self._last_error,
            "photos_count": len(photos),
            "photos": [os.path.basename(p) for p in photos],
            "rotation_mode": self.s.get("rotation_mode", DEFAULT_ROTATION_MODE),
        }


class BotManager:
    def __init__(self):
        self.instances = {}
        self.lock = threading.RLock()

    def start(self, settings):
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

    def stop(self, sid):
        with self.lock:
            inst = self.instances.get(sid)
            if not inst:
                return False
            try: inst.stop()
            except Exception: pass
            del self.instances[sid]
            return True

    def get(self, sid):
        return self.instances.get(sid)

    def status(self, sid):
        inst = self.instances.get(sid)
        if not inst:
            return {"error": "not_found"}
        return inst.status_dict()

    def send_command(self, sid, cmd, thread_id=None):
        inst = self.instances.get(sid)
        if not inst:
            return False
        inst.enqueue(cmd, thread_id)
        return True

    def list_all(self):
        return [inst.status_dict() for inst in self.instances.values()]

    def has(self, sid):
        return sid in self.instances


bot_manager = BotManager()
