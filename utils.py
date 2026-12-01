# utils.py
import os
import json
import time
from cryptography.fernet import Fernet
from config import (
    COOKIE_ENC_KEY,
    SESSIONS_DIR,
    UPLOADS_DIR,
    COOKIES_DIR,
    MODULES_DIR,
)


def _fernet():
    key = COOKIE_ENC_KEY.encode("utf-8") if isinstance(COOKIE_ENC_KEY, str) else COOKIE_ENC_KEY
    return Fernet(key)


def encrypt_json(data):
    return _fernet().encrypt(json.dumps(data, ensure_ascii=False).encode("utf-8"))


def decrypt_json(blob):
    raw = _fernet().decrypt(blob).decode("utf-8")
    return json.loads(raw)


def _extract_name_value(item):
    if not isinstance(item, dict):
        return None, None
    name = item.get("name") or item.get("key") or item.get("Name") or item.get("Key")
    value = item.get("value") or item.get("Value") or item.get("val")
    if name is not None and value is not None:
        n = str(name).strip()
        v = str(value).strip()
        if n:
            return n, v
    return None, None


def _parse_header(s):
    out = {}
    if not isinstance(s, str):
        return out
    for chunk in s.split(";"):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        k, v = chunk.split("=", 1)
        key = k.strip()
        val = v.strip()
        if key:
            out[key] = val
    return out


def _has_required(d):
    return isinstance(d, dict) and bool(d.get("c_user")) and bool(d.get("xs"))


def normalize_cookies(raw):
    """
    C3C / Appstate / MonokaiToolkit / header-string / dict — sab support.
    Returns dict of all parsed cookies if c_user and xs are present, else None.
    """
    if raw is None:
        return None

    if isinstance(raw, (int, float, bool)):
        return None

    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        if text.startswith("{") or text.startswith("["):
            try:
                parsed = json.loads(text)
                return normalize_cookies(parsed)
            except Exception:
                d = _parse_header(text)
                return d if _has_required(d) else None
        else:
            d = _parse_header(text)
            return d if _has_required(d) else None

    if isinstance(raw, dict):
        merged = {}
        for w in ("appstate", "cookies", "data"):
            if w in raw and isinstance(raw[w], (list, dict, str)):
                sub = normalize_cookies(raw[w])
                if isinstance(sub, dict):
                    merged.update(sub)

        if "cookie_string" in raw and isinstance(raw["cookie_string"], str):
            merged.update(_parse_header(raw["cookie_string"]))

        for k, v in raw.items():
            if k in ("appstate", "cookies", "data", "cookie_string"):
                continue
            if isinstance(v, dict):
                vv = v.get("value") if v.get("value") is not None else v.get("val")
                if vv is not None:
                    merged[str(k).strip()] = str(vv).strip()
            elif isinstance(v, (str, int, float)):
                merged[str(k).strip()] = str(v).strip()

        if "name" in merged and "value" in merged:
            single = {merged["name"]: merged["value"]}
            return single if _has_required(single) else None

        return merged if _has_required(merged) else None

    if isinstance(raw, list):
        out = {}
        for item in raw:
            if isinstance(item, dict):
                name, value = _extract_name_value(item)
                if name:
                    out[name] = value
            elif isinstance(item, str):
                out.update(_parse_header(item))
        return out if _has_required(out) else None

    return None


def cookies_to_c3c_list(cookies_dict):
    if not isinstance(cookies_dict, dict):
        return []
    return [
        {
            "key": str(k),
            "name": str(k),
            "value": str(v),
            "domain": ".facebook.com",
            "path": "/",
            "hostOnly": False,
            "secure": True,
            "httpOnly": str(k) in {"xs", "c_user", "fr", "datr", "sb"},
            "sameSite": "no_restriction",
        }
        for k, v in cookies_dict.items()
    ]


def ensure_dirs():
    os.makedirs(SESSIONS_DIR, exist_ok=True)
    os.makedirs(UPLOADS_DIR, exist_ok=True)
    os.makedirs(COOKIES_DIR, exist_ok=True)
    os.makedirs(MODULES_DIR, exist_ok=True)


def save_session(session_id, payload):
    ensure_dirs()
    path = os.path.join(SESSIONS_DIR, f"{session_id}.enc")
    with open(path, "wb") as f:
        f.write(encrypt_json(payload))
    return path


def load_session(session_id):
    path = os.path.join(SESSIONS_DIR, f"{session_id}.enc")
    if not os.path.exists(path):
        return None
    try:
        with open(path, "rb") as f:
            return decrypt_json(f.read())
    except Exception:
        return None


def delete_session(session_id):
    path = os.path.join(SESSIONS_DIR, f"{session_id}.enc")
    if os.path.exists(path):
        try:
            os.remove(path)
        except Exception:
            pass


def list_sessions():
    ensure_dirs()
    try:
        return sorted(
            f[:-4] for f in os.listdir(SESSIONS_DIR) if f.endswith(".enc")
        )
    except Exception:
        return []


def now_hms():
    return time.strftime("%H:%M:%S")
