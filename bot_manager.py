# bot_manager.py
import os
import re
import json
import random
import time
import asyncio
import inspect
import importlib.util
import threading
import traceback
from urllib.parse import unquote
from http.cookiejar import CookieJar, Cookie
from werkzeug.utils import secure_filename

from config import (
    MODULES_DIR,
    SESSIONS_DIR,
    MAX_BOTS_PER_INSTANCE,
    MAX_LOGS,
    DEFAULT_ALERT_TEXT,
    DEFAULT_PREFIX,
    PHOTO_ROTATION_MODES,
    DEFAULT_ROTATION_MODE,
)
from utils import now_hms, normalize_cookies, cookies_to_c3c_list

try:
    import aiohttp
    AIOHTTP_AVAILABLE = True
except Exception:
    aiohttp = None
    AIOHTTP_AVAILABLE = False

try:
    from fbchat_muqit import Client, ThreadType
    FBCHAT_AVAILABLE = True
    print("[bot_manager] fbchat-muqit loaded OK", flush=True)
except Exception as e:
    Client = None
    ThreadType = None
    FBCHAT_AVAILABLE = False
    print(f"[bot_manager] fbchat-muqit NOT available: {e}", flush=True)


LIVE_ALERT_TEXT = "i am here guys welcome karo hamara rk raja xwd here"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))


class SimpleThread:
    def __init__(self, tid: str, name: str = "", is_group: bool = True, uid: str = ""):
        self.id = str(tid)
        self.name = name or f"GC_{self.id[-8:]}"
        self.is_group = bool(is_group)
        self.uid = str(uid or "")
        self.type = getattr(ThreadType, "GROUP", "GROUP") if is_group else "USER"


async def _call_maybe_async(func, *args, **kwargs):
    if func is None:
        return None
    res = func(*args, **kwargs)
    if inspect.isawaitable(res):
        return await res
    return res


def parse_raw_cookie_string(raw_cookie: str) -> dict:
    parsed = {}
    if not raw_cookie or not isinstance(raw_cookie, str):
        return parsed
    for part in raw_cookie.strip().split(";"):
        chunk = part.strip()
        if not chunk or "=" not in chunk:
            continue
        k, v = chunk.split("=", 1)
        key = k.strip()
        val = v.strip()
        if key:
            parsed[key] = val
    return parsed


def _extract_dict_from_appstate_obj(obj) -> dict:
    out = {}
    if isinstance(obj, str):
        stripped = obj.strip()
        if not stripped:
            return out
        try:
            obj = json.loads(stripped)
        except Exception:
            return parse_raw_cookie_string(stripped)

    if isinstance(obj, dict):
        for w in ("cookies", "appstate", "data"):
            if w in obj and isinstance(obj[w], (list, dict, str)):
                out.update(_extract_dict_from_appstate_obj(obj[w]))
        if isinstance(obj.get("cookie_string"), str):
            out.update(parse_raw_cookie_string(obj["cookie_string"]))
        for k, v in obj.items():
            if k in ("cookies", "appstate", "data", "cookie_string"):
                continue
            if isinstance(v, dict):
                vv = v.get("value") if v.get("value") is not None else v.get("val")
                if vv is not None:
                    out[str(k).strip()] = str(vv).strip()
            elif isinstance(v, (str, int, float)):
                out[str(k).strip()] = str(v).strip()
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, dict):
                name = item.get("name") or item.get("key") or item.get("Name") or item.get("Key")
                val = (
                    item.get("value")
                    if item.get("value") is not None
                    else (item.get("Value") if item.get("Value") is not None else item.get("val"))
                )
                if name and val is not None:
                    out.setdefault(str(name).strip(), str(val).strip())
            elif isinstance(item, str):
                out.update(parse_raw_cookie_string(item))

    return out


def extract_all_cookies(raw_input) -> dict:
    merged = {}
    try:
        norm = normalize_cookies(raw_input)
        if isinstance(norm, dict):
            merged.update(norm)
    except Exception:
        pass

    extra = _extract_dict_from_appstate_obj(raw_input)
    for k, v in extra.items():
        merged.setdefault(k, v)

    lower_map = {str(k).lower(): str(v) for k, v in merged.items()}
    if "c_user" not in lower_map or "xs" not in lower_map:
        return {}
    merged.setdefault("c_user", lower_map["c_user"])
    merged.setdefault("xs", lower_map["xs"])
    return merged


def build_c3c_entries(cookies_dict: dict) -> list:
    entries = []
    seen = set()

    try:
        base_list = cookies_to_c3c_list(cookies_dict)
        if isinstance(base_list, list):
            for item in base_list:
                if isinstance(item, dict) and item.get("name"):
                    k = str(item["name"])
                    entry = dict(item)
                    entry.setdefault("key", k)
                    entry.setdefault("domain", ".facebook.com")
                    entry.setdefault("path", "/")
                    entry.setdefault("hostOnly", False)
                    entry.setdefault("httpOnly", k.lower() in {"xs", "c_user", "fr", "datr", "sb"})
                    entry.setdefault("secure", True)
                    entry.setdefault("sameSite", "no_restriction")
                    entries.append(entry)
                    seen.add(k)
    except Exception:
        pass

    for k, v in (cookies_dict or {}).items():
        key = str(k)
        if key in seen:
            continue
        seen.add(key)
        entries.append({
            "key": key,
            "name": key,
            "value": str(v),
            "domain": ".facebook.com",
            "path": "/",
            "hostOnly": False,
            "httpOnly": key.lower() in {"xs", "c_user", "fr", "datr", "sb"},
            "secure": True,
            "sameSite": "no_restriction",
        })
    return entries


def build_cookie_jar(cookies_dict: dict) -> CookieJar:
    jar = CookieJar()
    for name, val in (cookies_dict or {}).items():
        c = Cookie(
            version=0,
            name=str(name),
            value=str(val),
            port=None,
            port_specified=False,
            domain=".facebook.com",
            domain_specified=True,
            domain_initial_dot=True,
            path="/",
            path_specified=True,
            secure=True,
            expires=None,
            discard=True,
            comment=None,
            comment_url=None,
            rest={},
            rfc2109=False,
        )
        jar.set_cookie(c)
    return jar


def save_uploaded_module(uploaded_file, target_dir=MODULES_DIR):
    if not uploaded_file or not getattr(uploaded_file, "filename", None):
        return False, "Koi file select nahi ki gayi"

    safe_name = secure_filename(uploaded_file.filename)
    if not safe_name:
        return False, "Invalid file name"

    ext = os.path.splitext(safe_name)[1].lower()
    if ext not in (".txt", ".py"):
        return False, "Sirf .txt ya .py file allowed hai"

    os.makedirs(target_dir, exist_ok=True)
    dest_path = os.path.join(target_dir, safe_name)
    uploaded_file.save(dest_path)
    return True, dest_path


class CookieFallbackClient:
    """Fallback client that discovers group threads and sends messages via cookie session."""

    def __init__(self, uid: str, cookies: dict, session, log_fn):
        self.uid = str(uid)
        self.cookies = dict(cookies or {})
        self.session = session
        self.log = log_fn
        self._dtsg = None

    async def isLoggedIn(self):
        return bool(self.uid and self.cookies.get("xs"))

    def _cookie_header(self) -> str:
        return "; ".join(f"{k}={v}" for k, v in self.cookies.items())

    async def _ensure_token(self):
        if self._dtsg:
            return self._dtsg
        if not self.session or self.session.closed:
            return None
        headers = {
            "Cookie": self._cookie_header(),
            "Referer": "https://mbasic.facebook.com/",
        }
        for url in (
            "https://mbasic.facebook.com/",
            "https://m.facebook.com/",
            "https://www.facebook.com/",
        ):
            try:
                async with self.session.get(url, headers=headers, allow_redirects=True) as resp:
                    html = await resp.text(errors="ignore")
                    for marker in ('name="fb_dtsg" value="', '"fb_dtsg":"', '"token":"'):
                        idx = html.find(marker)
                        if idx != -1:
                            start = idx + len(marker)
                            end = html.find('"', start)
                            if end > start:
                                tok = html[start:end].strip()
                                if len(tok) > 8:
                                    self._dtsg = tok
                                    return tok
            except Exception:
                continue
        return None

    async def fetchThreadList(self, limit=50):
        threads = []
        seen = set()
        if not self.session or self.session.closed:
            return threads

        headers = {
            "Cookie": self._cookie_header(),
            "Referer": "https://mbasic.facebook.com/",
        }
        patterns = [
            r'href="[^"]*(?:tid=|/messages/(?:read|thread)/|/(?:t|messages)/)([^"&?/\\]+)',
            r'/(?:t|messages/thread)/([^"&?/\\?#]+)',
            r'tid=(cid\.[^"&\\]+|\d+)',
            r'"thread_fbid"\s*:\s*"?(\d+)"?',
            r'"thread_id"\s*:\s*"?([^",}\s]+)"?',
            r'"tid"\s*:\s*"?(cid\.g\.[^",}\s]+|\d+)"?',
        ]
        urls = (
            "https://mbasic.facebook.com/messages/",
            "https://mbasic.facebook.com/messages/?folder=inbox",
            "https://mbasic.facebook.com/messages/?more",
            "https://m.facebook.com/messages/",
            "https://www.facebook.com/messages/",
            "https://www.facebook.com/messages/t/",
        )
        for url in urls:
            try:
                async with self.session.get(url, headers=headers, allow_redirects=True) as resp:
                    html = unquote(await resp.text(errors="ignore"))
                    for pat in patterns:
                        for m in re.finditer(pat, html):
                            raw_token = m.group(1).strip()
                            is_explicit_group = ("cid.g." in raw_token) or ("g." in raw_token and raw_token.startswith("cid."))
                            clean_id = re.sub(r"^(?:cid\.g\.|cid\.c\.)", "", raw_token).strip()
                            if not clean_id or clean_id in seen or clean_id == self.uid:
                                continue
                            if clean_id.lower() in {"inbox", "t", "read", "thread", "new", "archived", "requests", "spam"}:
                                continue
                            if not clean_id.isdigit() and not is_explicit_group:
                                continue
                            seen.add(clean_id)
                            threads.append(
                                SimpleThread(
                                    clean_id,
                                    name=f"GC_{clean_id[-8:]}",
                                    is_group=True,
                                    uid=self.uid,
                                )
                            )
                            if len(threads) >= limit:
                                return threads
            except Exception as e:
                self.log(f"fetchThreadList err ({url}): {e}")
        return threads

    async def sendMessage(self, text, thread_id, thread_type=None, **kwargs):
        if not self.session or self.session.closed:
            raise RuntimeError("Fallback HTTP session closed")
        tok = await self._ensure_token()
        headers = {
            "Cookie": self._cookie_header(),
            "Referer": f"https://mbasic.facebook.com/messages/read/?tid={thread_id}",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        payload = {
            "body": text,
            "tids": str(thread_id),
            "ids": str(thread_id),
            "fb_dtsg": tok or "",
            "__user": self.uid,
        }
        for action_url in (
            "https://mbasic.facebook.com/messages/send/?icm=1",
            "https://m.facebook.com/messages/send/",
        ):
            try:
                async with self.session.post(action_url, data=payload, headers=headers, allow_redirects=True) as resp:
                    if resp.status in (200, 201, 202, 302):
                        return True
            except Exception as e:
                self.log(f"Fallback send err ({action_url}): {e}")
        raise RuntimeError("Fallback message send failed")

    async def changeThreadTitle(self, new_title, thread_id, thread_type=None):
        return True

    async def changeNickname(self, new_nickname, user_id, thread_id, thread_type=None):
        return True

    async def fetchMessageInfo(self, msg_id):
        return None

    async def listen(self):
        while True:
            await asyncio.sleep(5)


class BotInstance:
    def __init__(self, settings):
        self.s = dict(settings or {})
        self.sid = self.s["session_id"]
        self.status = "starting"
        self.logs = []
        self.loop = None
        self.client = None
        self._http_session = None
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
        self._discovered_gcs = []
        self._live_alert_gcs = []
        self._lock = threading.RLock()
        if self.s.get("rotation_mode") not in PHOTO_ROTATION_MODES:
            self.s["rotation_mode"] = DEFAULT_ROTATION_MODE

    def log(self, msg):
        line = {"t": now_hms(), "msg": str(msg)}
        with self._lock:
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
            cur.extend(new_paths or [])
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
        self._stop_flag = False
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
        finally:
            try:
                if self._http_session and not self._http_session.closed and self.loop and not self.loop.is_closed():
                    self.loop.run_until_complete(self._http_session.close())
            except Exception:
                pass
            try:
                if self.loop and not self.loop.is_closed():
                    self.loop.close()
            except Exception:
                pass

    async def _check_client_logged_in(self, client):
        if client is None:
            return False
        if inspect.iscoroutine(client) or inspect.isawaitable(client):
            client = await client

        for attr in ("isLoggedIn", "is_logged_in"):
            if hasattr(client, attr):
                try:
                    res = await _call_maybe_async(getattr(client, attr))
                    if bool(res):
                        return True
                except Exception:
                    pass

        uid = (
            getattr(client, "uid", None)
            or getattr(client, "user_id", None)
            or getattr(getattr(client, "state", None), "user_id", None)
            or getattr(getattr(client, "session", None), "uid", None)
        )
        return bool(uid)

    def _collect_cookie_candidates(self):
        candidates = []
        seen_sigs = set()

        def _add_candidate(label, raw_val):
            parsed = extract_all_cookies(raw_val)
            if not parsed:
                return
            sig = f"{parsed.get('c_user')}|{parsed.get('xs')}"
            if sig in seen_sigs:
                return
            seen_sigs.add(sig)
            candidates.append((label, parsed))

        if self.s.get("appstate"):
            _add_candidate("settings_appstate", self.s.get("appstate"))

        for appstate_file in [
            os.path.join(BASE_DIR, "appstate.json"),
            os.path.join(SESSIONS_DIR, "appstate.json"),
        ]:
            if os.path.isfile(appstate_file):
                try:
                    with open(appstate_file, "r", encoding="utf-8", errors="ignore") as fh:
                        _add_candidate(os.path.basename(appstate_file), fh.read())
                except Exception:
                    pass

        if self.s.get("cookies"):
            _add_candidate("primary", self.s.get("cookies"))

        extra_dirs = [SESSIONS_DIR, os.path.join(BASE_DIR, "cookies")]
        for d in extra_dirs:
            if not os.path.isdir(d):
                continue
            for fname in sorted(os.listdir(d)):
                if fname.startswith(f"{self.sid}_") and fname.endswith(".json"):
                    continue
                if not fname.lower().endswith((".json", ".txt")):
                    continue
                fpath = os.path.join(d, fname)
                try:
                    with open(fpath, "r", encoding="utf-8", errors="ignore") as fh:
                        _add_candidate(fname, fh.read())
                except Exception:
                    continue

        return candidates

    async def _get_or_create_session(self):
        if AIOHTTP_AVAILABLE:
            if self._http_session is None or self._http_session.closed:
                headers = {
                    "User-Agent": (
                        "Mozilla/5.0 (Linux; Android 13; CPH2729) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/120.0.0.0 Mobile Safari/537.36"
                    )
                }
                self._http_session = aiohttp.ClientSession(
                    headers=headers,
                    cookie_jar=aiohttp.CookieJar(unsafe=True),
                )
            return self._http_session
        return None

    async def _try_state_login(self, state_obj, cookies_dict):
        if state_obj is None:
            return None

        jar = build_cookie_jar(cookies_dict)
        sess = await self._get_or_create_session()

        for method_name in ("from_cookies", "load_cookies", "set_cookies"):
            if hasattr(state_obj, method_name):
                try:
                    res = await _call_maybe_async(getattr(state_obj, method_name), cookies_dict)
                    if res is not None and not isinstance(res, bool):
                        state_obj = res
                except Exception:
                    pass

        if hasattr(state_obj, "login"):
            for args in [(sess, jar), (jar, sess), (sess,), ()]:
                try:
                    res = await _call_maybe_async(state_obj.login, *args)
                    if res is not None and not isinstance(res, bool):
                        return res
                    return state_obj
                except TypeError:
                    continue
                except Exception as e:
                    self.log(f"State login skipped ({e})")
                    return state_obj

        return state_obj

    async def _login_single_candidate(self, label, cookies):
        cookie_file_list = os.path.join(SESSIONS_DIR, f"{self.sid}_list.json")
        cookie_file_wrapped = os.path.join(SESSIONS_DIR, f"{self.sid}_wrapped.json")
        cookie_file_dict = os.path.join(SESSIONS_DIR, f"{self.sid}_dict.json")

        c3c_list = build_c3c_entries(cookies)
        with open(cookie_file_list, "w", encoding="utf-8") as f:
            json.dump(c3c_list, f, indent=2)
        with open(cookie_file_wrapped, "w", encoding="utf-8") as f:
            json.dump({"cookies": c3c_list}, f, indent=2)
        with open(cookie_file_dict, "w", encoding="utf-8") as f:
            json.dump(cookies, f, indent=2)

        last_err = None

        if hasattr(Client, "startSession"):
            for path_arg in (cookie_file_list, cookie_file_wrapped):
                try:
                    c = await _call_maybe_async(Client.startSession, path_arg)
                    if await self._check_client_logged_in(c):
                        return c, None
                except Exception as e:
                    last_err = e
                    self.log(f"startSession({os.path.basename(path_arg)}) info: {e}")

        for kw_name, path_arg in (
            ("cookies_file_path", cookie_file_list),
            ("cookie_path", cookie_file_list),
            ("cookies_path", cookie_file_list),
        ):
            try:
                c = Client(**{kw_name: path_arg})
                if inspect.isawaitable(c):
                    c = await c
                if await self._check_client_logged_in(c):
                    return c, None
            except TypeError:
                continue
            except Exception as e:
                last_err = e
                self.log(f"Client({kw_name}) info: {e}")

        for direct_arg in (c3c_list, cookies):
            try:
                c = Client(direct_arg)
                if inspect.isawaitable(c):
                    c = await c
                if await self._check_client_logged_in(c):
                    return c, None
            except Exception as e:
                last_err = e
                self.log(f"Client(direct) info: {e}")

        try:
            from fbchat_muqit import State
            st = State.from_json_cookies(cookie_file_list)
            if inspect.isawaitable(st):
                st = await st
            st = await self._try_state_login(st, cookies)
            for c_kwargs in ({"cookies": c3c_list}, {"cookie_jar": build_cookie_jar(cookies)}):
                try:
                    c = Client(**c_kwargs)
                    if inspect.isawaitable(c):
                        c = await c
                    if await self._check_client_logged_in(c):
                        return c, None
                except TypeError:
                    continue
        except Exception as e:
            last_err = e

        try:
            sess = await self._get_or_create_session()
            if sess is not None and cookies.get("c_user") and cookies.get("xs"):
                self.log("🔄 Using direct cookie session fallback...")
                fb_client = CookieFallbackClient(
                    uid=cookies.get("c_user"),
                    cookies=cookies,
                    session=sess,
                    log_fn=self.log,
                )
                return fb_client, None
        except Exception as e:
            last_err = e

        return None, (last_err or RuntimeError("Login methods did not establish an active session"))

    async def _main(self):
        if not FBCHAT_AVAILABLE:
            self.log("❌ fbchat-muqit install nahi hai")
            self.status = "error"
            return

        os.makedirs(SESSIONS_DIR, exist_ok=True)
        candidates = self._collect_cookie_candidates()
        if not candidates:
            self.log("❌ Koi valid appstate ya cookies nahi mili (c_user + xs zaroori)")
            self.status = "error"
            return

        login_ok = False
        last_err = None

        for label, cookies in candidates:
            if self._stop_flag:
                return

            self.log(f"🔑 Trying [{label}] ({len(cookies)} cookies) · c_user={cookies.get('c_user')}")
            try:
                client_obj, err = await self._login_single_candidate(label, cookies)
                if err is not None:
                    last_err = err
                if client_obj is not None:
                    self.client = client_obj
                    login_ok = True
                    uid = getattr(self.client, "uid", None) or cookies.get("c_user") or "?"
                    self.status = "running"
                    self.log(f"✅ Logged in via [{label}] UID {uid}")
                    break
                self.log(f"⚠️ [{label}] se login nahi hua, agla appstate/cookie try kar rahe hain...")
            except Exception as e:
                last_err = e
                self.log(f"⚠️ [{label}] login error: {e}")

        if not login_ok:
            self.log(f"❌ Sab login methods fail. Last: {last_err}")
            if "async_get_token" in str(last_err or ""):
                self.log("⚠️ Tip: 'async_get_token' nahi mil raha — account checkpoint/logout ya session expire ho sakta hai.")
            self.log("❌ APPSTATE / COOKIES EXPIRE HO GAYI — fresh appstate/cookies export karo")
            self.status = "error"
            return

        self._register_handlers()
        asyncio.create_task(self._broadcast_live())

        try:
            await asyncio.gather(self._listen_loop(), self._command_loop())
        except asyncio.CancelledError:
            pass
        except Exception as e:
            self.log(f"❌ Loop crash: {e}")
            self.status = "error"

    async def _send_messenger_text(self, thread_id, text, thread_type=None, reply_to_id=None):
        if not thread_id or not self.client:
            return
        t_type = thread_type or (getattr(ThreadType, "GROUP", None) if ThreadType else None)

        sig_params = set()
        try:
            sig_params = set(inspect.signature(self.client.sendMessage).parameters.keys())
        except Exception:
            pass

        kwargs = {}
        if t_type is not None and "thread_type" in sig_params:
            kwargs["thread_type"] = t_type
        if reply_to_id:
            for r_key in ("reply_to_id", "reply_to", "quote_id"):
                if r_key in sig_params:
                    kwargs[r_key] = reply_to_id
                    break

        try:
            if t_type is not None and "thread_type" not in sig_params:
                await _call_maybe_async(self.client.sendMessage, text, thread_id, t_type, **kwargs)
            else:
                await _call_maybe_async(self.client.sendMessage, text, thread_id, **kwargs)
        except TypeError:
            if t_type is not None:
                await _call_maybe_async(self.client.sendMessage, text, thread_id, t_type)
            else:
                await _call_maybe_async(self.client.sendMessage, text, thread_id)

    def _manual_gc_ids(self):
        raw_list = []
        for key in ("gc_ids", "target_gcs", "thread_id", "gc_id", "group_id"):
            val = self.s.get(key)
            if isinstance(val, (list, tuple)):
                raw_list.extend(str(x).strip() for x in val if str(x).strip())
            elif isinstance(val, str) and val.strip():
                raw_list.extend(p.strip() for p in re.split(r"[,;\s]+", val.strip()) if p.strip())
        seen = []
        for item in raw_list:
            clean = re.sub(r"^(?:cid\.g\.|cid\.c\.)", "", item).strip()
            if clean and clean not in seen:
                seen.append(clean)
        return seen

    async def _broadcast_live(self):
        await asyncio.sleep(2)
        sent_threads = set()
        alerted_gcs = []
        bot_uid = str(getattr(self.client, "uid", None) or self.s.get("uid") or "")

        found_gcs = []
        seen_ids = set()

        for g_id in self._manual_gc_ids():
            if g_id not in seen_ids:
                seen_ids.add(g_id)
                found_gcs.append({"id": g_id, "name": f"GC_{g_id[-8:]}", "uid": bot_uid})

        try:
            threads = await _call_maybe_async(self.client.fetchThreadList, limit=50)
        except Exception as e:
            self.log(f"live: fetch fail: {e}")
            threads = []

        for t in threads or []:
            t_id = str(getattr(t, "id", "") or "")
            if not t_id or t_id in seen_ids:
                continue
            t_name = str(getattr(t, "name", "") or f"GC_{t_id[-8:]}")
            t_uid = str(getattr(t, "uid", None) or bot_uid)
            is_grp = (getattr(t, "type", None) == ThreadType.GROUP) or bool(getattr(t, "is_group", False))
            if is_grp:
                seen_ids.add(t_id)
                found_gcs.append({"id": t_id, "name": t_name, "uid": t_uid})

        with self._lock:
            self._discovered_gcs = found_gcs

        if found_gcs:
            self.log(f"📋 ID me {len(found_gcs)} GCs mile (UID: {bot_uid}): {', '.join(g['id'] for g in found_gcs)}")
        else:
            self.log(f"⚠️ Koi GC list fetch nahi ho payi (UID: {bot_uid})")

        for g in found_gcs:
            if self._stop_flag:
                break
            g_id = g["id"]
            if g_id in sent_threads:
                continue
            try:
                await self._send_messenger_text(g_id, LIVE_ALERT_TEXT, thread_type=ThreadType.GROUP)
                sent_threads.add(g_id)
                alerted_gcs.append(g)
                self.log(f"📣 Live alert sent → GC: {g_id} | UID: {g['uid']}")
                await asyncio.sleep(1.0)
            except Exception as e:
                self.log(f"live msg fail {g_id} (UID {g['uid']}): {e}")

        with self._lock:
            self._live_alert_gcs = alerted_gcs

        self.log(f"✅ Live alert sent to {len(alerted_gcs)} groups")

    def _register_handlers(self):
        try:
            client = self.client

            async def _on_title_change(mid=None, author_id=None, new_title=None, thread_id=None, **kw):
                if thread_id in self.locked_titles and new_title != self.locked_titles[thread_id]:
                    try:
                        await _call_maybe_async(
                            client.changeThreadTitle, self.locked_titles[thread_id], thread_id, ThreadType.GROUP
                        )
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
                        await _call_maybe_async(
                            client.changeNickname, locks[str(changed_for)], changed_for, thread_id, ThreadType.GROUP
                        )
                        await self._send_alert(thread_id, "⚠️ Nickname change revert kiya.")
                    except Exception as e:
                        self.log(f"nick revert fail: {e}")

            if hasattr(client, "onNicknameChange"):
                client.onNicknameChange = _on_nick_change

            async def _on_people_added(added_ids=None, author_id=None, thread_id=None, **kw):
                if not added_ids or not thread_id:
                    return
                try:
                    bot_uid = getattr(self.client, "uid", None) or self.s.get("uid")
                    if bot_uid and str(bot_uid) in [str(x) for x in added_ids]:
                        prefix = self.s.get("prefix") or DEFAULT_PREFIX
                        await self._send_messenger_text(
                            thread_id,
                            f"🤖 **RK RAJA XWD — LIVE** 🤖\n\n"
                            f"✅ Bot Messenger group me active hai!\n\n"
                            f"📟 Prefix: `{prefix}` (or `/`, ya direct `help`)\n"
                            f"📖 Guide: `help`",
                            thread_type=ThreadType.GROUP,
                        )
                except Exception as e:
                    self.log(f"live msg fail: {e}")

            if hasattr(client, "onPeopleAdded"):
                client.onPeopleAdded = _on_people_added

            async def _on_msg(message=None, author_id=None, message_object=None, thread_id=None, **kwargs):
                try:
                    msg_obj = message or message_object or kwargs
                    text = (
                        getattr(msg_obj, "text", None)
                        or getattr(msg_obj, "body", None)
                        or (msg_obj.get("text") if isinstance(msg_obj, dict) else "")
                        or ""
                    ).strip()
                    if not text:
                        return

                    sender_id = (
                        author_id
                        or getattr(msg_obj, "author_id", None)
                        or getattr(msg_obj, "sender_id", None)
                        or (msg_obj.get("author_id") if isinstance(msg_obj, dict) else None)
                    )

                    admin_uid = str(self.s.get("uid") or "").strip()
                    if not admin_uid or str(sender_id or "").strip() != admin_uid:
                        return

                    t_id = (
                        thread_id
                        or getattr(msg_obj, "thread_id", None)
                        or (msg_obj.get("thread_id") if isinstance(msg_obj, dict) else None)
                    )
                    reply_to = (
                        getattr(msg_obj, "reply_to_id", None)
                        or getattr(msg_obj, "id", None)
                        or getattr(msg_obj, "mid", None)
                        or (msg_obj.get("reply_to_id") if isinstance(msg_obj, dict) else None)
                    )
                    t_type = getattr(msg_obj, "thread_type", None) or ThreadType.GROUP

                    if t_id in self._flows:
                        await self._handle_flow_input(text, t_id, t_type, reply_to)
                        return

                    prefix = self.s.get("prefix") or DEFAULT_PREFIX
                    low = text.lower()
                    if low in ("help", "/help", f"{prefix}help", "h", "/h", f"{prefix}h"):
                        await self._handle_command("help", t_id, reply_to, t_type)
                        return

                    if text.startswith("/"):
                        cmd_text = text[1:]
                    elif prefix and text.startswith(prefix):
                        cmd_text = text[len(prefix):]
                    else:
                        return

                    await self._handle_command(cmd_text, t_id, reply_to, t_type)
                except Exception as e:
                    self.log(f"msg handler err: {e}")

            if hasattr(client, "onMessage"):
                client.onMessage = _on_msg

            self.log("📡 Messenger handlers registered")
        except Exception as e:
            self.log(f"Handler register fail: {e}")

    async def _listen_loop(self):
        try:
            if hasattr(self.client, "listen"):
                await _call_maybe_async(self.client.listen)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            if not self._stop_flag:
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

    async def _send_alert(self, thread_id, extra="", thread_type=None):
        if not thread_id:
            return
        t_type = thread_type or ThreadType.GROUP
        text = self.s.get("alert_text") or DEFAULT_ALERT_TEXT
        if extra:
            text = f"{text}\n{extra}"
        photo = self._pick_photo()
        try:
            if photo and hasattr(self.client, "sendLocalImage"):
                with open(photo, "rb") as f:
                    await _call_maybe_async(
                        self.client.sendLocalImage,
                        f,
                        message=text,
                        thread_id=thread_id,
                        thread_type=t_type,
                    )
            else:
                await self._send_messenger_text(thread_id, text, thread_type=t_type)
        except Exception as e:
            self.log(f"alert fail: {e}")

    async def _start_np_flow(self, thread_id, thread_type=None, reply_to_id=None):
        if not thread_id:
            return
        if thread_id in self._flows:
            await self._reply(thread_id, "⚠️ Ek flow already chal raha hai. `cancel` likho pehle.", thread_type, reply_to_id)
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
            await self._reply(
                thread_id,
                "❌ Koi module nahi mila.\n"
                "📄 Dashboard se TXT/PY file upload karo (file ka naam hi module name hoga)",
                thread_type,
                reply_to_id,
            )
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
        await self._reply(thread_id, "\n".join(lines), thread_type, reply_to_id)

    async def _handle_flow_input(self, text, thread_id, thread_type=None, reply_to_id=None):
        flow = self._flows.get(thread_id)
        if not flow:
            return
        step = flow["step"]
        data = flow["data"]

        if text.lower() in ("cancel", "exit", "stop"):
            del self._flows[thread_id]
            await self._reply(thread_id, "❌ NP flow cancelled", thread_type, reply_to_id)
            return

        if step == "select":
            try:
                idx = int(text) - 1
                if idx < 0 or idx >= len(data["available"]):
                    raise ValueError
                mod_name = data["available"][idx]
                data["module"] = mod_name
                data["name"] = mod_name
                flow["step"] = "time"
                await self._reply(
                    thread_id,
                    f"✅ Module: **{mod_name}**\n\n"
                    f"⏱️ Ab **time** dalo (seconds me — e.g. 3, 5, 10)",
                    thread_type,
                    reply_to_id,
                )
            except Exception:
                await self._reply(
                    thread_id,
                    f"❌ Invalid. 1 se {len(data['available'])} ke beech number dalo\n"
                    f"Ya `cancel` likho",
                    thread_type,
                    reply_to_id,
                )

        elif step == "time":
            try:
                t = int(text)
                if t < 1 or t > 3600:
                    raise ValueError
                data["time"] = t
                flow["step"] = "confirm"
                await self._reply(
                    thread_id,
                    "📋 **CONFIRM**\n"
                    "━━━━━━━━━━━━━━\n"
                    f"• Module: **{data['module']}**\n"
                    f"• Time: **{data['time']}s**\n"
                    "━━━━━━━━━━━━━━\n\n"
                    "✅ `start` likho → run\n"
                    "❌ `cancel` likho → exit",
                    thread_type,
                    reply_to_id,
                )
            except Exception:
                await self._reply(thread_id, "❌ Valid time (1-3600 sec, e.g. 5)", thread_type, reply_to_id)

        elif step == "confirm":
            if text.lower() in ("start", "yes", "ok", "y", "run"):
                mod = data["module"]
                t = data["time"]
                nm = data.get("name") or mod
                del self._flows[thread_id]
                await self._run_module_with_config(mod, thread_id, t, nm, thread_type, reply_to_id)
            else:
                await self._reply(thread_id, "❓ `start` ya `cancel` likho", thread_type, reply_to_id)

    async def _run_module_with_config(self, name, thread_id, time_sec, display_name, thread_type=None, reply_to_id=None):
        py_path = os.path.join(MODULES_DIR, f"{name}.py")
        txt_path = os.path.join(MODULES_DIR, f"{name}.txt")
        if os.path.exists(txt_path):
            await self._run_txt_module(name, txt_path, thread_id, time_sec, display_name, thread_type, reply_to_id)
        elif os.path.exists(py_path):
            await self._run_py_module(name, py_path, thread_id, time_sec, display_name, thread_type, reply_to_id)
        else:
            await self._reply(thread_id, f"❌ Module `{name}` nahi mila", thread_type, reply_to_id)

    async def _run_txt_module(self, name, txt_path, thread_id, time_sec, display_name, thread_type=None, reply_to_id=None):
        if self.running_modules.get(name):
            await self._reply(thread_id, f"⚠️ `{name}` already running — pehle `stop {name}`", thread_type, reply_to_id)
            return
        try:
            with open(txt_path, "r", encoding="utf-8") as f:
                msgs = [l.strip() for l in f if l.strip() and not l.strip().startswith("#")]
        except Exception as e:
            await self._reply(thread_id, f"❌ Read fail: {e}", thread_type, reply_to_id)
            return
        if not msgs:
            await self._reply(thread_id, f"❌ `{name}.txt` khali hai", thread_type, reply_to_id)
            return

        t_type = thread_type or ThreadType.GROUP

        async def _runner():
            i = 0
            try:
                while True:
                    if thread_id:
                        try:
                            await self._send_messenger_text(thread_id, msgs[i % len(msgs)], thread_type=t_type)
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
        await self._reply(
            thread_id,
            f"▶️ **{display_name}** started\n"
            f"• File: `{name}.txt` ({len(msgs)} msgs)\n"
            f"• Time: {time_sec}s\n"
            f"⏹️ Stop: `stop {name}`",
            thread_type,
            reply_to_id,
        )

    async def _run_py_module(self, name, py_path, thread_id, time_sec, display_name, thread_type=None, reply_to_id=None):
        if self.running_modules.get(name):
            await self._reply(thread_id, f"⚠️ `{name}` already running", thread_type, reply_to_id)
            return
        try:
            spec = importlib.util.spec_from_file_location(f"mod_{name}_{self.sid}", py_path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            if not hasattr(mod, "start"):
                await self._reply(thread_id, f"❌ `{name}` me `start()` nahi hai", thread_type, reply_to_id)
                return
            task = asyncio.create_task(
                mod.start(self.client, thread_id, self.log, time_sec, display_name)
            )
            self.running_modules[name] = task
            await self._reply(
                thread_id,
                f"▶️ **{display_name}** started (py)\n"
                f"• Module: `{name}`\n"
                f"• Time: {time_sec}s",
                thread_type,
                reply_to_id,
            )
        except Exception as e:
            await self._reply(thread_id, f"❌ {e}", thread_type, reply_to_id)

    async def _handle_command(self, raw, thread_id=None, reply_to_id=None, thread_type=None):
        raw = (raw or "").strip()
        if not raw:
            return
        parts = raw.split(" ", 1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""
        prefix = self.s.get("prefix") or DEFAULT_PREFIX

        if cmd in ("help", "h"):
            await self._reply(thread_id, self._help_text(prefix), thread_type, reply_to_id)
        elif cmd in ("start", "status"):
            active = len([v for v in self.running_modules.values() if v])
            msg = (
                f"👑 **RK RAJA XWD** 👑\n🟢 ONLINE\n━━━━━━━━━━━━━━\n"
                f"🔒 Title locks: {len(self.locked_titles)}\n"
                f"👤 Nick locks: {sum(len(v) for v in self.locked_nicknames.values())}\n"
                f"⚙️ Modules: {active}\n"
                f"📸 Photos: {len(self._photos())} ({self.s.get('rotation_mode')})\n"
                f"👤 Admin UID: `{self.s.get('uid')}`\n"
                f"━━━━━━━━━━━━━━\n📖 `help`"
            )
            await self._reply(thread_id, msg, thread_type, reply_to_id)
        elif cmd == "locktitle":
            if not arg or not thread_id:
                await self._reply(thread_id, f"Usage: `{prefix}locktitle <new name>`", thread_type, reply_to_id)
                return
            self.locked_titles[thread_id] = arg
            try:
                await _call_maybe_async(self.client.changeThreadTitle, arg, thread_id, ThreadType.GROUP)
                await self._reply(thread_id, f"✅ Group name lock: **{arg}**\n🛡️ Auto-revert on change", thread_type, reply_to_id)
            except Exception as e:
                await self._reply(thread_id, f"❌ {e}", thread_type, reply_to_id)
        elif cmd == "unlocktitle":
            if thread_id:
                self.locked_titles.pop(thread_id, None)
                await self._reply(thread_id, "🔓 Group name unlocked", thread_type, reply_to_id)
        elif cmd == "nicklock":
            if not arg or not thread_id or not reply_to_id:
                await self._reply(thread_id, f"Reply kisi member ke msg par, phir: `{prefix}nicklock <nickname>`", thread_type, reply_to_id)
                return
            try:
                info = await _call_maybe_async(self.client.fetchMessageInfo, reply_to_id)
                target = getattr(info, "author_id", None)
            except Exception as e:
                await self._reply(thread_id, f"❌ {e}", thread_type, reply_to_id)
                return
            self.locked_nicknames.setdefault(thread_id, {})[str(target)] = arg
            try:
                await _call_maybe_async(self.client.changeNickname, arg, target, thread_id, ThreadType.GROUP)
                await self._reply(thread_id, f"✅ Nickname lock: **{arg}**\n🛡️ Auto-revert", thread_type, reply_to_id)
            except Exception as e:
                await self._reply(thread_id, f"❌ {e}", thread_type, reply_to_id)
        elif cmd == "nickunlock":
            if not thread_id or not reply_to_id:
                await self._reply(thread_id, "Reply karke likho `nickunlock`", thread_type, reply_to_id)
                return
            try:
                info = await _call_maybe_async(self.client.fetchMessageInfo, reply_to_id)
                target = str(getattr(info, "author_id", ""))
            except Exception as e:
                await self._reply(thread_id, f"❌ {e}", thread_type, reply_to_id)
                return
            self.locked_nicknames.get(thread_id, {}).pop(target, None)
            await self._reply(thread_id, "🔓 Nickname unlocked", thread_type, reply_to_id)
        elif cmd in ("npstart", "np"):
            await self._start_np_flow(thread_id, thread_type, reply_to_id)
        elif cmd == "run":
            if not arg:
                await self._reply(thread_id, f"Menu ke liye: `{prefix}npstart`", thread_type, reply_to_id)
                return
            await self._run_module_with_config(arg.lower(), thread_id, 3, arg, thread_type, reply_to_id)
        elif cmd == "stop":
            if not arg:
                await self._reply(thread_id, f"Usage: `{prefix}stop np1`", thread_type, reply_to_id)
                return
            await self._stop_module(arg.lower(), thread_id, thread_type=thread_type, reply_to_id=reply_to_id)
        elif cmd == "stopall":
            for n in list(self.running_modules.keys()):
                await self._stop_module(n, thread_id, quiet=True, thread_type=thread_type, reply_to_id=reply_to_id)
            await self._reply(thread_id, "⏹️ All modules stopped", thread_type, reply_to_id)
        elif cmd == "list":
            files = []
            if os.path.isdir(MODULES_DIR):
                files = [f[:-4] for f in os.listdir(MODULES_DIR) if f.endswith(".txt")]
                files += [f[:-3] for f in os.listdir(MODULES_DIR) if f.endswith(".py")]
            running = [k for k, v in self.running_modules.items() if v]
            await self._reply(
                thread_id,
                f"📦 Available: `{', '.join(sorted(set(files))) or 'none'}`\n"
                f"▶️ Running: `{', '.join(running) or 'none'}`",
                thread_type,
                reply_to_id,
            )
        elif cmd == "testalert":
            await self._send_alert(thread_id, "🧪 Test alert", thread_type=thread_type)
        else:
            await self._reply(thread_id, f"❓ Unknown: `{cmd}`\n`help` likho saare commands ke liye", thread_type, reply_to_id)

    def _help_text(self, prefix):
        p = prefix
        return (
            "👑 **RK RAJA XWD — ALL COMMANDS** 👑\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "📖 **HELP & STATUS**\n"
            f"  `help` / `{p}help` / `/help` — saare commands\n"
            f"  `status` / `{p}status` / `start` — bot status\n\n"
            "🔒 **GROUP NAME LOCK**\n"
            f"  `{p}locktitle <name>` — set + lock\n"
            f"  `{p}unlocktitle` — unlock\n\n"
            "👤 **NICKNAME LOCK**\n"
            f"  Reply + `{p}nicklock <nickname>` — lock\n"
            f"  Reply + `{p}nickunlock` — unlock\n\n"
            "⚙️ **NP SPAM & MODULES**\n"
            f"  `{p}npstart` / `np` — interactive menu\n"
            f"  `{p}run <module>` — direct module run\n"
            f"  `{p}stop <module>` — module stop\n"
            f"  `{p}stopall` — sab modules band\n"
            f"  `{p}list` — available & running list\n\n"
            "📸 **ALERTS**\n"
            f"  `{p}testalert` — test photo/text alert\n\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"🔐 **Admin UID:** `{self.s.get('uid') or 'Any'}`\n"
            "📄 **Upload:** File ke original naam se module save hota hai\n\n"
            "🔥 **RK RAJA XWD — MESSENGER CONTROL** 🔥"
        )

    async def _reply(self, thread_id, text, thread_type=None, reply_to_id=None):
        if not thread_id:
            self.log(f"→ {text}")
            return
        try:
            await self._send_messenger_text(thread_id, text, thread_type=thread_type, reply_to_id=reply_to_id)
        except Exception as e:
            self.log(f"reply fail: {e}")

    async def _stop_module(self, name, thread_id=None, quiet=False, thread_type=None, reply_to_id=None):
        task = self.running_modules.get(name)
        if task:
            task.cancel()
            self.running_modules[name] = None
            self.log(f"⏹️ {name} stopped")
            if not quiet:
                await self._reply(thread_id, f"⏹️ `{name}` stopped", thread_type, reply_to_id)
        else:
            if not quiet:
                await self._reply(thread_id, f"⚠️ `{name}` chal nahi raha", thread_type, reply_to_id)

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

        with self._lock:
            discovered = list(self._discovered_gcs)
            alerted = list(self._live_alert_gcs)
            recent_logs = list(self.logs[-150:])

        return {
            "session_id": self.sid,
            "status": self.status,
            "uid": self.s.get("uid"),
            "prefix": self.s.get("prefix"),
            "alert_text": self.s.get("alert_text"),
            "locks": len(self.locked_titles),
            "nickname_locks": sum(len(v) for v in self.locked_nicknames.values()),
            "modules_running": [k for k, v in self.running_modules.items() if v],
            "modules_available": mods,
            "active_flows": len(self._flows),
            "logs": recent_logs,
            "uptime": int(time.time() - self.started_at),
            "last_error": self._last_error,
            "photos_count": len(photos),
            "photos": [os.path.basename(p) for p in photos],
            "rotation_mode": self.s.get("rotation_mode", DEFAULT_ROTATION_MODE),
            "groups_found": discovered,
            "groups_count": len(discovered),
            "live_alert_groups": alerted,
            "live_alert_count": len(alerted),
        }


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
