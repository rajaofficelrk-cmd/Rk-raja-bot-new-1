# config.py
import os

SECRET_KEY = os.environ.get("SECRET_KEY", "change-me-please-32chars-minimum-xyz")
APP_PASSWORD = os.environ.get("APP_PASSWORD", "rkraja123")
PORT = int(os.environ.get("PORT", 5000))

COOKIE_ENC_KEY = os.environ.get(
    "COOKIE_ENC_KEY",
    "V9wS2rZ3tLk1aQp8mN4bXc7vYd6uHgJfE5iKoP0nMsA="
)

DATA_DIR = "data"
SESSIONS_DIR = os.path.join(DATA_DIR, "sessions")
UPLOADS_DIR = os.path.join(DATA_DIR, "uploads")
MODULES_DIR = "modules"

DEFAULT_PREFIX = "!"
DEFAULT_ALERT_TEXT = "RK RAJA XWD IDHER HI HAI LAGAO JOR"

MAX_BOTS_PER_INSTANCE = 8
MAX_LOGS = 400

# ---- NEW: Photo settings ----
MAX_PHOTOS = 15                              # per session max
PHOTO_ROTATION_MODES = ("random", "sequential")
DEFAULT_ROTATION_MODE = "random"

MIN_SPAM_DELAY = 3
