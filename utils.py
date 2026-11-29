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

def normalize_cookies(raw):
    """Accept dict / list / JSON string. Returns dict with c_user+xs or None."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return None

    if isinstance(raw, dict):
        cookies = {k: v for k, v in raw.items() if isinstance(v, str)}
        if "c_user" in cookies and "xs" in cookies:
            return cookies
        return None

    if isinstance(raw, list):
        out = {}
        for item in raw:
            if isinstance(item, dict) and "name" in item and "value" in item:
                out[item["name"]] = item["value"]
        if "c_user" in out and "xs" in out:
            return out
        return None

    return None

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
        return [f[:-4] for f in os.listdir(SESSIONS_DIR) if f.endswith(".enc")]
    except Exception:
        return []

def now_hms():
    return time.strftime("%H:%M:%S")
