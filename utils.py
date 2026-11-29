# utils.py
import os, json, time, base64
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
# UNIVERSAL COOKIE NORMALIZER
# Supports: dict, list[name/value], list[key/value], wrapped,
#           cookie header string, Netscape-ish formats
# ============================================================
def _extract_pairs(item):
    """Ek item se (name, value) nikalo chahe wo koi bhi format ho."""
    if not isinstance(item, dict):
        return None, None
    name = item.get("name") or item.get("key") or item.get("Name") or item.get("Key")
    value = item.get("value") or item.get("Value") or item.get("val")
    if name and value is not None:
        return str(name), str(value)
    return None, None


def _to_dict_from_list(lst):
    out = {}
    for item in lst:
        name, value = _extract_pairs(item)
        if name:
            out[name] = value
    return out


def _parse_cookie_header(s):
    """Parse 'c_user=123; xs=abc; datr=xyz' into dict."""
    out = {}
    for chunk in s.split(";"):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        k, v = chunk.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def normalize_cookies(raw):
    """
    Accept karta hai:
      1. Dict: {"c_user": "...", "xs": "..."}
      2. Wrapped: {"cookies": [...]}
      3. List: [{"name": "c_user", "value": "..."}, ...]
      4. List: [{"key": "c_user", "value": "..."}, ...]
      5. Cookie header string: "c_user=...; xs=...; datr=..."
      6. Nested: {"c_user": {"value": "..."}}
    Returns: dict with at least c_user + xs, ya None
    """
    if raw is None:
        return None

    # If raw is a string
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw:
            return None
        # Try JSON first
        if raw.startswith("{") or raw.startswith("["):
            try:
                raw = json.loads(raw)
            except Exception:
                # JSON fail — maybe cookie header string
                d = _parse_cookie_header(raw)
                return d if "c_user" in d and "xs" in d else None
        else:
            # Cookie header string
            d = _parse_cookie_header(raw)
            return d if "c_user" in d and "xs" in d else None

    # If raw is a dict
    if isinstance(raw, dict):
        # Wrapped case: {"cookies": [...]}
        if "cookies" in raw and isinstance(raw["cookies"], list):
            return normalize_cookies(raw["cookies"])

        # Nested case: {"c_user": {"value": "123"}, ...}
        out = {}
        for k, v in raw.items():
            if isinstance(v, dict):
                vv = v.get("value") or v.get("val")
                if vv is not None:
                    out[str(k)] = str(vv)
            elif isinstance(v, (str, int, float)):
                out[str(k)] = str(v)

        # Also handle case where dict has "name"/"value" itself
        if "name" in out and "value" in out:
            nm, val = out.get("name"), out.get("value")
            d = {nm: val}
            return d if "c_user" in d and "xs" in d else None

        if "c_user" in out and "xs" in out:
            return out
        return None

    # If raw is a list
    if isinstance(raw, list):
        out = _to_dict_from_list(raw)
        if "c_user" in out and "xs" in out:
            return out
        return None

    return None


# ============================================================
# Convert dict → fbchat-muqit compatible list format
# ============================================================
def cookies_to_c3c_list(cookies_dict):
    """
    fbchat-muqit expects list: [{"name": "...", "value": "...", "domain": "...", ...}]
    Ye function dict ko us format me convert karta hai.
    """
    result = []
    for name, value in cookies_dict.items():
        result.append({
            "name": name,
            "value": str(value),
            "domain": ".facebook.com",
            "path": "/",
            "secure": True,
            "httpOnly": False,
        })
    return result


# ============================================================
# Session disk storage (encrypted)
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
