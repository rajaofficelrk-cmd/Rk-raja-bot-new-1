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


# ============================================================
# UNIVERSAL COOKIE / APPSTATE PARSER
# Supports: dict, list[name/value], list[key/value],
#           appstate array, wrapped dict, header string, nested
# ============================================================
def _extract_name_value(item):
    if not isinstance(item, dict):
        return None, None
    name = item.get("name") or item.get("key") or item.get("Name") or item.get("Key")
    value = item.get("value") or item.get("Value") or item.get("val")
    if name and value is not None:
        return str(name), str(value)
    return None, None


def normalize_cookies(raw):
    """
    Accept:
      1. Dict: {"c_user": "...", "xs": "..."}
      2. Wrapped: {"cookies": [...]}
      3. List: [{"name": "c_user", "value": "..."}, ...]      ← C3C / EditThisCookie
      4. List: [{"key": "c_user", "value": "..."}, ...]       ← Appstate / Monocles
      5. Cookie header string: "c_user=...; xs=...; datr=..."
      6. Nested: {"c_user": {"value": "..."}}
    Returns dict with at least c_user + xs, or None.
    """
    if raw is None:
        return None

    # ---- String ----
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw:
            return None
        if raw.startswith("{") or raw.startswith("["):
            try:
                raw = json.loads(raw)
            except Exception:
                d = _parse_header(raw)
                return d if _has_required(d) else None
        else:
            d = _parse_header(raw)
            return d if _has_required(d) else None

    # ---- Dict ----
    if isinstance(raw, dict):
        # Appstate wrapper: {"appstate": [...]} ya {"cookies": [...]}
        for wrapper in ("appstate", "cookies", "data"):
            if wrapper in raw and isinstance(raw[wrapper], list):
                return normalize_cookies(raw[wrapper])

        out = {}
        for k, v in raw.items():
            if isinstance(v, dict):
                vv = v.get("value") or v.get("val")
                if vv is not None:
                    out[str(k)] = str(vv)
            elif isinstance(v, (str, int, float)):
                out[str(k)] = str(v)

        # Agar khud dict ka name/value ho
        if "name" in out and "value" in out:
            d = {out["name"]: out["value"]}
            return d if _has_required(d) else None

        if _has_required(out):
            return out
        return None

    # ---- List (C3C / Appstate / Monocles) ----
    if isinstance(raw, list):
        out = {}
        for item in raw:
            name, value = _extract_name_value(item)
            if name:
                out[name] = value
        return out if _has_required(out) else None

    return None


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


# ============================================================
# Convert dict → fbchat-muqit C3C-list format
# ============================================================
def cookies_to_c3c_list(cookies_dict):
    return [
        {
            "name": k,
            "value": str(v),
            "domain": ".facebook.com",
            "path": "/",
            "secure": True,
            "httpOnly": False,
        }
        for k, v in cookies_dict.items()
    ]


# ============================================================
# Session storage
# ============================================================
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
