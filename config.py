# config.py
import os
import base64
from cryptography.fernet import Fernet

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

SECRET_KEY = os.environ.get(
    "SECRET_KEY",
    "rkraja_xwd_secure_secret_key_2024_a7f3k9m2p8q5r1t6",
)

# Password fixed — koi env var nahi chahiye
APP_PASSWORD = "rkraja7065"

PORT = int(os.environ.get("PORT", 5000))

# Valid 32-byte URL-safe base64 Fernet key
_DEFAULT_KEY = Fernet.generate_key().decode("utf-8")


def _valid_key(k: str) -> bool:
    try:
        raw = base64.urlsafe_b64decode(k.encode("utf-8"))
        return len(raw) == 32
    except Exception:
        return False


_env_key = (os.environ.get("COOKIE_ENC_KEY") or "").strip()
COOKIE_ENC_KEY = _env_key if (_env_key and _valid_key(_env_key)) else _DEFAULT_KEY

DATA_DIR = os.path.join(BASE_DIR, "data")
SESSIONS_DIR = os.path.join(DATA_DIR, "sessions")
UPLOADS_DIR = os.path.join(DATA_DIR, "uploads")
COOKIES_DIR = os.path.join(BASE_DIR, "cookies")
MODULES_DIR = os.path.join(BASE_DIR, "modules")
APPSTATE_FILE = os.path.join(BASE_DIR, "appstate.json")

DEFAULT_PREFIX = "!"
DEFAULT_ALERT_TEXT = "RK RAJA XWD IDHER HI HAI LAGAO JOR"

MAX_BOTS_PER_INSTANCE = 8
MAX_LOGS = 400
MAX_PHOTOS = 15
PHOTO_ROTATION_MODES = ("random", "sequential")
DEFAULT_ROTATION_MODE = "random"
MIN_SPAM_DELAY = 3
