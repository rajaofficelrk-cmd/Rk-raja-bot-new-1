# config.py
import os, base64

SECRET_KEY = os.environ.get("SECRET_KEY", "change-me-please-32chars-minimum-xyzabc")
APP_PASSWORD = os.environ.get("APP_PASSWORD", "rkraja123")
PORT = int(os.environ.get("PORT", 5000))

# ---- Fernet key with validation ----
_DEFAULT_KEY = "V9wS2rZ3tLk1aQp8mN4bXc7vYd6uHgJfE5iKoP0nMsA="

def _valid_key(k):
    try:
        b = base64.urlsafe_b64decode(k)
        return len(b) == 32
    except Exception:
        return False

_env_key = (os.environ.get("COOKIE_ENC_KEY") or "").strip()

if _env_key and _valid_key(_env_key):
    COOKIE_ENC_KEY = _env_key
elif _valid_key(_DEFAULT_KEY):
    COOKIE_ENC_KEY = _DEFAULT_KEY
else:
    from cryptography.fernet import Fernet
    COOKIE_ENC_KEY = Fernet.generate_key().decode()
    print("[config] COOKIE_ENC_KEY invalid, generated temp key (sessions reset on restart)")

# ---- Paths ----
DATA_DIR = "data"
SESSIONS_DIR = os.path.join(DATA_DIR, "sessions")
UPLOADS_DIR = os.path.join(DATA_DIR, "uploads")
MODULES_DIR = "modules"

# ---- Defaults ----
DEFAULT_PREFIX = "!"
DEFAULT_ALERT_TEXT = "RK RAJA XWD IDHER HI HAI LAGAO JOR"

# ---- Limits ----
MAX_BOTS_PER_INSTANCE = 8
MAX_LOGS = 400
MAX_PHOTOS = 15
PHOTO_ROTATION_MODES = ("random", "sequential")
DEFAULT_ROTATION_MODE = "random"
MIN_SPAM_DELAY = 3
