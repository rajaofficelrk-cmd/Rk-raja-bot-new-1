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


LIVE_ALERT_TEXT = "🚀 RK RAJA XWD BOT LIVE 🚀\n✅ Bot active hai!\n📖 Guide: `/help`"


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
        self._flows = {}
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

    # ---------------- Lifecycle ----------------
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

    # ================================================================
    # MAIN LOGIN — 4 METHODS + WRAPPED COOKIE JSON
    # ================================================================
    async def _main(self):
        if not FBCHAT_AVAILABLE:
            self.log("❌ fbchat-muqit install nahi hai")
            self.status = "error"
            return

        # ---- 1. Normalize cookies (any format) ----
        cookies = normalize_cookies(self.s.get("cookies"))
        if not cookies:
            self.log("❌ Cookies invalid (c_user + xs zaroori)")
            self.status = "error"
            return

        self.log(f"🔑 Cookies parsed: {len(cookies)} entries · c_user={cookies.get('c_user')}")

        # ---- 2. Write MULTIPLE cookie file formats ----
        cookie_file_wrapped = os.path.join(SESSIONS_DIR, f"{self.sid}_wrapped.json")
        cookie_file_list = os.path.join(SESSIONS_DIR, f"{self.sid}_list.json")
        cookie_file_flat = os.path.join(SESSIONS_DIR, f"{self.sid}_flat.json")

        try:
            c3c_list = cookies_to_c3c_list(cookies)  # list of {name, value, domain...}

            # Format A: {"cookies": [...]}  ← fbchat-muqit preferred
            with open(cookie_file_wrapped, "w", encoding="utf-8") as f:
                json.dump({"cookies": c3c_list}, f, indent=2)

            # Format B: [...]  ← raw list
            with open(cookie_file_list, "w", encoding="utf-8") as f:
                json.dump(c3c_list, f, indent=2)

            # Format C: {"c_user": "...", "xs": "..."}  ← flat dict
            with open(cookie_file_flat, "w", encoding="utf-8") as f:
                json.dump(cookies, f, indent=2)

            self.log(f"🔑 3 cookie files ready ({len(c3c_list)} entries)")
        except Exception as e:
            self.log(f"❌ Cookie write fail: {e}")
            self.status = "error"
            return

        # ---- 3. Try 4 login methods ----
        login_ok = False
        last_err = None

        # --- Method 1: Client(cookies_file_path=wrapped) ---
        if not login_ok:
            try:
                self.log("🔑 Method 1: Client(cookies_file_path=wrapped)...")
                self.client = Client(cookies_file_path=cookie_file_wrapped)
                if hasattr(self.client, "isLoggedIn"):
                    if await self.client.isLoggedIn():
                        login_ok = True
                        self.status = "running"
                        self.log(f"✅ Logged in (M1) UID {getattr(self.client, 'uid', '?')}")
                elif getattr(self.client, "uid", None):
                    login_ok = True
                    self.status = "running"
                    self.log(f"✅ Logged in (M1 uid) UID {self.client.uid}")
            except Exception as e:
                last_err = e
                self.log(f"Method 1 fail: {e}")

        # --- Method 2: Client.startSession(wrapped) ---
        if not login_ok:
            try:
                self.log("🔑 Method 2: Client.startSession(wrapped)...")
                self.client = await Client.startSession(cookie_file_wrapped)
                if await self.client.isLoggedIn():
                    login_ok = True
                    self.status = "running"
                    self.log(f"✅ Logged in (M2) UID {self.client.uid}")
            except Exception as e:
                last_err = e
                self.log(f"Method 2 fail: {e}")

        # --- Method 3: Client.startSession(list) ---
        if not login_ok:
            try:
                self.log("🔑 Method 3: Client.startSession(list)...")
                self.client = await Client.startSession(cookie_file_list)
                if await self.client.isLoggedIn():
                    login_ok = True
                    self.status = "running"
                    self.log(f"✅ Logged in (M3) UID {self.client.uid}")
            except Exception as e:
                last_err = e
                self.log(f"Method 3 fail: {e}")

        # --- Method 4: State.from_json_cookies → login ---
        if not login_ok:
            try:
                self.log("🔑 Method 4: State.from_json_cookies...")
                from fbchat_muqit import State
                state = State.from_json_cookies(cookie_file_wrapped)
                await state.login()
                self.client = Client(state=state)
                if await self.client.isLoggedIn():
                    login_ok = True
                    self.status = "running"
                    self.log(f"✅ Logged in (M4) UID {self.client.uid}")
            except Exception as e:
                last_err = e
                self.log(f"Method 4 fail: {e}")

        # ---- 4. Final check ----
        if not login_ok:
            self.log(f"❌ Sab login methods fail. Last: {last_err}")
            self.log("❌ COOKIES EXPIRE HO GAYI — fresh cookies export karo (naya xs chahiye)")
            self.status = "error"
            return

        # ---- 5. Register handlers + start loops ----
        self._register_handlers()
        asyncio.create_task(self._broadcast_live())

        try:
            await asyncio.gather(self._listen_loop(), self._command_loop())
        except asyncio.CancelledError:
            pass
        except Exception as e:
            self.log(f"❌ Loop crash: {e}")
            self.status = "error"

    # ---------------- Broadcast Live ----------------
    async def _broadcast_live(self):
        await asyncio.sleep(3)
        try:
            threads = await self.client.fetchThreadList(limit=30)
        except Exception as e:
            self.log(f"live: fetch fail: {e}")
            return
        count = 0
        for t in threads or []:
            try:
                if getattr(t, "type", None) == ThreadType.GROUP:
                    res = self.client.sendMessage(LIVE_ALERT_TEXT, t.id, ThreadType.GROUP)
                    if asyncio.iscoroutine(res):
                        await res
                    count += 1
                    await asyncio.sleep(1.2)
            except Exception as e:
                self.log(f"live msg fail {getattr(t, 'id', '?')}: {e}")
        self.log(f"✅ Live alert sent to {count} groups")

    # ---------------- Handlers ----------------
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
                        await client.sendMessage(
                            f"🤖 **RK RAJA XWD — LIVE** 🤖\n\n"
                            f"✅ Bot group me active hai!\n\n"
                            f"📟 Prefix: `{prefix}` (or `/`)\n"
                            f"📖 Guide: `/help`",
                            thread_id, ThreadType.GROUP)
                except Exception as e:
                    self.log(f"live msg fail: {e}")
            if hasattr(client, "onPeopleAdded"):
                client.onPeopleAdded = _on_people_added

            async def _on_msg(message, **kwargs):
                try:
                    text = (getattr(message, "text", "") or "").strip()
                    if not text:
                        return
                    if str(getattr(message, "author_id", "")) != str(self.s["uid"]):
                        return
                    thread_id = getattr(message, "thread_id", None)
                    reply_to = getattr(message, "reply_to_id", None)

                    if thread_id in self._flows:
                        await self._handle_flow_input(text, thread_id)
                        return

                    prefix = self.s.get("prefix") or DEFAULT_PREFIX
                    if text.startswith("/"):
                        cmd_text = text[1:]
                    elif text.startswith(prefix):
                        cmd_text = text[len(prefix):]
                    else:
                        return
                    await self._handle_command(cmd_text, thread_id, reply_to)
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

    # ---------------- Alert ----------------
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
                    res = self.client.sendLocalImage(f, message=text, thread_id=thread_id, thread_type=ThreadType.GROUP)
                    if asyncio.iscoroutine(res):
                        await res
            else:
                res = self.client.sendMessage(text, thread_id, ThreadType.GROUP)
                if asyncio.iscoroutine(res):
                    await res
        except Exception as e:
            self.log(f"alert fail: {e}")

    # ---------------- NP Flow ----------------
    async def _start_np_flow(self, thread_id):
        if not thread_id:
            return
        if thread_id in self._flows:
            await self._reply(thread_id, "⚠️ Ek flow already chal raha hai. `cancel` likho pehle.")
            return

        py_set, txt_set = set(), set()
        if os.path.isdir(MODULES_DIR):
            for f in os.listdir(MODULES_DIR):
                if f.endswith(".py"):
                    py_set.add(f[:-3])
                elif f.endswith(".txt"):
                    txt_set.add(f[:-4])

        all_modules = sorted(txt_set | py_set)
        if not all_modules:
            await self._reply(thread_id,
                "❌ Koi module nahi mila.\n"
                "📄 Dashboard se TXT upload karo (name: np1, np2, np3)")
            return

        lines = ["🎯 **NP START** — Module select karo:\n"]
        for i, m in enumerate(all_modules, 1):
            txt_p = os.path.join(MODULES_DIR, f"{m}.txt")
            py_p = os.path.join(MODULES_DIR, f"{m}.py")
            if os.path.exists(txt_p):
                try:
                    with open(txt_p, "r", encoding="utf-8") as f:
                        cnt = sum(1 for l in f if l.strip() and not l.strip().startswith("#"))
                    lines.append(f"  **{i}.** `{m}`  📄 {cnt} msgs")
                except Exception:
                    lines.append(f"  **{i}.** `{m}`  📄 ?")
            elif os.path.exists(py_p):
                lines.append(f"  **{i}.** `{m}`  🐍 py")

        lines.append("\n📟 Sirf **number** reply karo (1, 2, 3...)")
        lines.append("❌ `cancel` likho → exit")
        self._flows[thread_id] = {"step": "select", "data": {"available": all_modules}}
        await self._reply(thread_id, "\n".join(lines))

    async def _handle_flow_input(self, text, thread_id):
        flow = self._flows.get(thread_id)
        if not flow:
            return
        step = flow["step"]
        data = flow["data"]

        if text.lower() in ("cancel", "exit", "stop"):
            del self._flows[thread_id]
            await self._reply(thread_id, "❌ NP flow cancelled")
            return

        if step == "select":
            try:
                idx = int(text) - 1
                if idx < 0 or idx >= len(data["available"]):
                    raise ValueError
                data["module"] = data["available"][idx]
                flow["step"] = "time"
                await self._reply(thread_id,
                    f"✅ Module: **{data['module']}**\n\n"
                    f"⏱️ Ab **time** dalo (seconds me — e.g. 3, 5, 10)")
            except Exception:
                await self._reply(thread_id,
                    f"❌ Invalid. 1 se {len(data['available'])} ke beech number dalo\n"
                    f"Ya `cancel` likho")

        elif step == "time":
            try:
                t = int(text)
                if t < 1 or t > 3600:
                    raise ValueError
                data["time"] = t
                flow["step"] = "name"
                await self._reply(thread_id,
                    f"✅ Time: **{t}s**\n\n"
                    f"📝 Ab **name** dalo (session ka display name)")
            except Exception:
                await self._reply(thread_id, "❌ Valid time (1-3600 sec, e.g. 5)")

        elif step == "name":
            if not text or len(text) > 50:
                await self._reply(thread_id, "❌ Valid name (1-50 chars)")
                return
            data["name"] = text
            flow["step"] = "confirm"
            await self._reply(thread_id,
                "📋 **CONFIRM**\n"
                "━━━━━━━━━━━━━━\n"
                f"• Module: **{data['module']}**\n"
                f"• Time: **{data['time']}s**\n"
                f"• Name: **{data['name']}**\n"
                "━━━━━━━━━━━━━━\n\n"
                "✅ `start` likho → run\n"
                "❌ `cancel` likho → exit")

        elif step == "confirm":
            if text.lower() in ("start", "yes", "ok", "y", "run"):
                mod = data["module"]
                t = data["time"]
                nm = data["name"]
                del self._flows[thread_id]
                await self._run_module_with_config(mod, thread_id, t, nm)
            else:
                await self._reply(thread_id, "❓ `start` ya `cancel` likho")

    async def _run_module_with_config(self, name, thread_id, time_sec, display_name):
        py_path = os.path.join(MODULES_DIR, f"{name}.py")
        txt_path = os.path.join(MODULES_DIR, f"{name}.txt")
        if os.path.exists(txt_path):
            await self._run_txt_module(name, txt_path, thread_id, time_sec, display_name)
        elif os.path.exists(py_path):
            await self._run_py_module(name, py_path, thread_id, time_sec, display_name)
        else:
            await self._reply(thread_id, f"❌ Module `{name}` nahi mila")

    async def _run_txt_module(self, name, txt_path, thread_id, time_sec, display_name):
        if self.running_modules.get(name):
            await self._reply(thread_id, f"⚠️ `{name}` already running — pehle `stop {name}`")
            return
        try:
            with open(txt_path, "r", encoding="utf-8") as f:
                msgs = [l.strip() for l in f if l.strip() and not l.strip().startswith("#")]
        except Exception as e:
            await self._reply(thread_id, f"❌ Read fail: {e}")
            return
        if not msgs:
            await self._reply(thread_id, f"❌ `{name}.txt` khali hai")
            return

        async def _runner():
            i = 0
            try:
                while True:
                    if thread_id:
                        try:
                            res = self.client.sendMessage(msgs[i % len(msgs)], thread_id)
                            if asyncio.iscoroutine(res):
                                await res
                            i += 1
                        except Exception as e:
                            self.log(f"{name} send err: {e}")
                    await asyncio.sleep(max(1, time_sec))
            except asyncio.CancelledError:
                self.log(f"{name} stopped ({display_name})")
                raise

        task = asyncio.create_task(_runner())
        self.running_modules[name] = task
        self.log(f"▶️ {name} started ({display_name})")
        await self._reply(thread_id,
            f"▶️ **{display_name}** started\n"
            f"• File: `{name}.txt` ({len(msgs)} msgs)\n"
            f"• Time: {time_sec}s\n"
            f"⏹️ Stop: `stop {name}`")

    async def _run_py_module(self, name, py_path, thread_id, time_sec, display_name):
        if self.running_modules.get(name):
            await self._reply(thread_id, f"⚠️ `{name}` already running")
            return
        try:
            spec = importlib.util.spec_from_file_location(f"mod_{name}_{self.sid}", py_path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            if not hasattr(mod, "start"):
                await self._reply(thread_id, f"❌ `{name}` me `start()` nahi hai")
                return
            task = asyncio.create_task(
                mod.start(self.client, thread_id, self.log, time_sec, display_name)
            )
            self.running_modules[name] = task
            await self._reply(thread_id,
                f"▶️ **{display_name}** started (py)\n"
                f"• Module: `{name}`\n"
                f"• Time: {time_sec}s")
        except Exception as e:
            await self._reply(thread_id, f"❌ {e}")

    # ---------------- Commands ----------------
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
            msg = (f"👑 **RK RAJA XWD** 👑\n🟢 ONLINE\n━━━━━━━━━━━━━━\n"
                   f"🔒 Title locks: {len(self.locked_titles)}\n"
                   f"👤 Nick locks: {sum(len(v) for v in self.locked_nicknames.values())}\n"
                   f"⚙️ Modules: {active}\n"
                   f"📸 Photos: {len(self._photos())} ({self.s.get('rotation_mode')})\n"
                   f"👤 Admin UID: `{self.s.get('uid')}`\n"
                   f"━━━━━━━━━━━━━━\n📖 `{prefix}help`")
            await self._reply(thread_id, msg)
        elif cmd == "locktitle":
            if not arg or not thread_id:
                await self._reply(thread_id, f"Usage: `{prefix}locktitle <new name>`")
                return
            self.locked_titles[thread_id] = arg
            try:
                await self.client.changeThreadTitle(arg, thread_id, ThreadType.GROUP)
                await self._reply(thread_id, f"✅ Group name lock: **{arg}**\n🛡️ Auto-revert on change")
            except Exception as e:
                await self._reply(thread_id, f"❌ {e}")
        elif cmd == "unlocktitle":
            if thread_id:
                self.locked_titles.pop(thread_id, None)
                await self._reply(thread_id, "🔓 Group name unlocked")
        elif cmd == "nicklock":
            if not arg or not thread_id or not reply_to_id:
                await self._reply(thread_id, f"Reply kisi member ke msg par, phir: `{prefix}nicklock <nickname>`")
                return
            try:
                target = (await self.client.fetchMessageInfo(reply_to_id)).author_id
            except Exception as e:
                await self._reply(thread_id, f"❌ {e}")
                return
            self.locked_nicknames.setdefault(thread_id, {})[str(target)] = arg
            try:
                await self.client.changeNickname(arg, target, thread_id, ThreadType.GROUP)
                await self._reply(thread_id, f"✅ Nickname lock: **{arg}**\n🛡️ Auto-revert")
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
            await self._reply(thread_id, "🔓 Nickname unlocked")
        elif cmd in ("npstart", "np"):
            await self._start_np_flow(thread_id)
        elif cmd == "run":
            if not arg:
                await self._reply(thread_id, f"Menu ke liye: `{prefix}npstart`")
                return
            await self._run_module_with_config(arg.lower(), thread_id, 3, arg)
        elif cmd == "stop":
            if not arg:
                await self._reply(thread_id, f"Usage: `{prefix}stop np1`")
                return
            await self._stop_module(arg.lower(), thread_id)
        elif cmd == "stopall":
            for n in list(self.running_modules.keys()):
                await self._stop_module(n, thread_id, quiet=True)
            await self._reply(thread_id, "⏹️ All modules stopped")
        elif cmd == "list":
            files = []
            if os.path.isdir(MODULES_DIR):
                files = [f[:-4] for f in os.listdir(MODULES_DIR) if f.endswith(".txt")]
                files += [f[:-3] for f in os.listdir(MODULES_DIR) if f.endswith(".py")]
            running = [k for k, v in self.running_modules.items() if v]
            await self._reply(thread_id,
                f"📦 Available: `{', '.join(sorted(set(files))) or 'none'}`\n"
                f"▶️ Running: `{', '.join(running) or 'none'}`")
        elif cmd == "testalert":
            await self._send_alert(thread_id, "🧪 Test alert")
        else:
            await self._reply(thread_id, f"❓ Unknown: `{cmd}`\n`{prefix}help`")

    def _help_text(self, prefix):
        p = prefix
        return (
            "👑 **RK RAJA XWD — FULL GUIDE** 👑\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "🔒 **GROUP NAME LOCK**\n"
            f"  `{p}locktitle <name>` — set + lock\n"
            f"  `{p}unlocktitle` — unlock\n"
            "  → Auto-revert + photo alert on change\n\n"
            "👤 **NICKNAME LOCK**\n"
            f"  Reply + `{p}nicklock <nickname>`\n"
            f"  Reply + `{p}nickunlock`\n"
            "  → Auto-revert + photo alert\n\n"
            "⚙️ **NP SPAM (TXT FILES)**\n"
            f"  `{p}npstart` — menu kholo\n"
            "  → Module select (np1, np2, np3...)\n"
            "  → Time dalo (seconds)\n"
            "  → Name dalo (display)\n"
            "  → `start` likho → run\n"
            f"  `{p}stop np1` — stop\n"
            f"  `{p}stopall` — sab band\n"
            f"  `{p}list` — all modules\n\n"
            "📸 **PHOTOS & ALERTS**\n"
            "  Dashboard se upload\n"
            f"  `{p}testalert` — test\n\n"
            "📊 **OTHER**\n"
            f"  `{p}status` — bot status\n"
            f"  `{p}help` — ye guide\n\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "🔐 **Only Admin UID can run commands**\n"
            "📄 **TXT Files:** Dashboard → TXT Modules → Upload\n\n"
            "🔥 **RK RAJA XWD — FULL CONTROL** 🔥"
        )

    async def _reply(self, thread_id, text):
        if not thread_id:
            self.log(f"→ {text}")
            return
        try:
            res = self.client.sendMessage(text, thread_id, ThreadType.GROUP)
            if asyncio.iscoroutine(res):
                await res
        except Exception as e:
            self.log(f"reply fail: {e}")

    async def _stop_module(self, name, thread_id=None, quiet=False):
        task = self.running_modules.get(name)
        if task:
            task.cancel()
            self.running_modules[name] = None
            self.log(f"⏹️ {name} stopped")
            if not quiet:
                await self._reply(thread_id, f"⏹️ `{name}` stopped")
        else:
            if not quiet:
                await self._reply(thread_id, f"⚠️ `{name}` chal nahi raha")

    def enqueue(self, cmd, thread_id=None):
        self._cmd_queue.append({"cmd": cmd, "thread_id": thread_id})

    def stop(self):
        self._stop_flag = True
        for t in list(self.running_modules.values()):
            if t:
                t.cancel()
        self.running_modules.clear()
        self._flows.clear()
        self.status = "stopped"

    def status_dict(self):
        photos = self._photos()
        mods = []
        if os.path.isdir(MODULES_DIR):
            for f in sorted(os.listdir(MODULES_DIR)):
                if f.endswith(".txt"):
                    try:
                        with open(os.path.join(MODULES_DIR, f), "r", encoding="utf-8") as fh:
                            cnt = sum(1 for l in fh if l.strip() and not l.strip().startswith("#"))
                        mods.append({"name": f[:-4], "type": "txt", "count": cnt})
                    except Exception:
                        mods.append({"name": f[:-4], "type": "txt", "count": 0})
                elif f.endswith(".py"):
                    mods.append({"name": f[:-3], "type": "py", "count": 0})
        return {"session_id": self.sid, "status": self.status, "uid": self.s.get("uid"),
                "prefix": self.s.get("prefix"), "alert_text": self.s.get("alert_text"),
                "locks": len(self.locked_titles),
                "nickname_locks": sum(len(v) for v in self.locked_nicknames.values()),
                "modules_running": [k for k, v in self.running_modules.items() if v],
                "modules_available": mods,
                "active_flows": len(self._flows),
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
