# utils.py
import os, json, time
from cryptography.fernet import Fernet
from config import COOKIE_ENC_KEY, SESSIONS_DIR

def _fernet():
    key = COOKIE_ENC_KEY.encode() if isinstance(COOKIE_ENC_KEY, str) else COOKIE_ENC_KEY
    return Fernet(key)

def encrypt_json(data):
    return _fernet().encrypt(json.dumps(data).encode())

def decrypt_json(blob):
    return json.loads(_fernet().decrypt(blob).decode())

def _extract_name_value(item):
    if not isinstance(item, dict):
        return None, None
    name = item.get("name") or item.get("key") or item.get("Name") or item.get("Key")
    value = item.get("value") or item.get("Value") or item.get("val")
    return (str(name), str(value)) if name and value is not None else (None, None)

def _parse_header(s):
    out = {}
    for chunk in s.split(";"):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        k, v = chunk.split("=", 1)
        out[k.strip()] = v.strip()
    return out

def _has_required(d):
    return isinstance(d, dict) and "c_user" in d and "xs" in d

def normalize_cookies(raw):
    """C3C / Appstate / MonokaiToolkit / header-string / dict — sab support."""
    if raw is None:
        return None

    if isinstance(raw, str):
        raw = raw.strip()
        if not raw:
            return None
        # Try JSON first
        if raw.startswith("{") or raw.startswith("["):
            try:
                raw = json.loads(raw)
            except Exception:
                d = _parse_header(raw)
                return d if _has_required(d) else None
        else:
            # Header string (e.g. c_user=...; xs=...;)
            d = _parse_header(raw)
            return d if _has_required(d) else None

    if isinstance(raw, dict):
        for w in ("appstate", "cookies", "data"):
            if w in raw and isinstance(raw[w], (list, dict)):
                return normalize_cookies(raw[w])
        out = {}
        for k, v in raw.items():
            if isinstance(v, dict):
                vv = v.get("value") or v.get("val")
                if vv is not None:
                    out[str(k)] = str(vv)
            elif isinstance(v, (str, int, float)):
                out[str(k)] = str(v)
        if "name" in out and "value" in out:
            d = {out["name"]: out["value"]}
            return d if _has_required(d) else None
        return out if _has_required(out) else None

    if isinstance(raw, list):
        out = {}
        for item in raw:
            name, value = _extract_name_value(item)
            if name:
                out[name] = value
        return out if _has_required(out) else None

    return None

def cookies_to_c3c_list(cookies_dict):
    return [{"name": k, "value": str(v), "domain": ".facebook.com",
             "path": "/", "secure": True, "httpOnly": False}
            for k, v in cookies_dict.items()]

def ensure_dirs():
    os.makedirs(SESSIONS_DIR, exist_ok=True)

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
    with open(path, "rb") as f:
        return decrypt_json(f.read())

def delete_session(session_id):
    path = os.path.join(SESSIONS_DIR, f"{session_id}.enc")
    if os.path.exists(path):
        os.remove(path)

def list_sessions():
    ensure_dirs()
    return [f[:-4] for f in os.listdir(SESSIONS_DIR) if f.endswith(".enc")]

def now_hms():
    return time.strftime("%H:%M:%S")
