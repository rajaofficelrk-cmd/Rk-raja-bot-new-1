# app.py
import os, uuid, time, traceback
from functools import wraps
from flask import (
    Flask, request, render_template, jsonify, redirect,
    url_for, session, send_from_directory,
)
from config import (
    SECRET_KEY, APP_PASSWORD, UPLOADS_DIR, SESSIONS_DIR,
    DEFAULT_ALERT_TEXT, DEFAULT_PREFIX,
    MAX_PHOTOS, PHOTO_ROTATION_MODES, DEFAULT_ROTATION_MODE,
)
from utils import (
    normalize_cookies, save_session, load_session, delete_session,
    list_sessions, ensure_dirs,
)
from bot_manager import bot_manager

app = Flask(__name__)
app.secret_key = SECRET_KEY

# ---- Startup dirs ----
try:
    ensure_dirs()
    os.makedirs(UPLOADS_DIR, exist_ok=True)
    print(f"[startup] dirs OK · sessions={SESSIONS_DIR} · uploads={UPLOADS_DIR}", flush=True)
except Exception as e:
    print(f"[startup] dir error: {e}", flush=True)
    traceback.print_exc()


# ---- Global error handler ----
@app.errorhandler(Exception)
def handle_error(e):
    tb = traceback.format_exc()
    print("=== UNHANDLED ERROR ===", flush=True)
    print(tb, flush=True)
    return (
        "<pre style='color:#ff5c8a;background:#0a0a14;padding:20px;"
        "font-family:monospace;white-space:pre-wrap;'>" + tb + "</pre>"
    ), 500


def login_required(f):
    @wraps(f)
    def wrapper(*a, **kw):
        if not session.get("authed"):
            return redirect(url_for("login"))
        return f(*a, **kw)
    return wrapper


def _ext(name):
    if "." in name:
        return "." + name.rsplit(".", 1)[1].lower()
    return ".jpg"


@app.route("/healthz")
def healthz():
    return "ok", 200


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        if request.form.get("password", "") == APP_PASSWORD:
            session["authed"] = True
            return redirect(url_for("index"))
        return render_template("login.html", error="❌ Galat password")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
@login_required
def index():
    return render_template(
        "index.html",
        default_prefix=DEFAULT_PREFIX,
        default_alert=DEFAULT_ALERT_TEXT,
        default_rotation=DEFAULT_ROTATION_MODE,
        max_photos=MAX_PHOTOS,
    )


@app.route("/dashboard/<sid>")
@login_required
def dashboard(sid):
    if not bot_manager.has(sid):
        return redirect(url_for("index"))
    return render_template("dashboard.html", session_id=sid)


@app.route("/api/start", methods=["POST"])
@login_required
def api_start():
    try:
        uid = (request.form.get("uid") or "").strip()
        prefix = (request.form.get("prefix") or DEFAULT_PREFIX).strip() or DEFAULT_PREFIX
        alert_text = (request.form.get("alert_text") or DEFAULT_ALERT_TEXT).strip()
        cookies_raw = (request.form.get("cookies") or "").strip()
        rotation_mode = (request.form.get("rotation_mode") or DEFAULT_ROTATION_MODE).strip()
        if rotation_mode not in PHOTO_ROTATION_MODES:
            rotation_mode = DEFAULT_ROTATION_MODE

        if not uid or not cookies_raw:
            return jsonify({"error": "UID aur cookies dono zaroori"}), 400

        cookies = normalize_cookies(cookies_raw)
        if not cookies:
            return jsonify({"error": "Cookies invalid (c_user & xs zaroori)"}), 400

        sid = uuid.uuid4().hex[:10]
        updir = os.path.join(UPLOADS_DIR, sid)
        os.makedirs(updir, exist_ok=True)

        photos = []
        files = request.files.getlist("photos") or []
        files = [f for f in files if f and f.filename]
        if len(files) > MAX_PHOTOS:
            return jsonify({"error": f"Max {MAX_PHOTOS} photos"}), 400

        for i, f in enumerate(files):
            p = os.path.join(updir, f"photo_{int(time.time())}_{i}{_ext(f.filename)}")
            f.save(p)
            photos.append(p)

        if not photos:
            for key in ("photo1", "photo2"):
                if key in request.files and request.files[key].filename:
                    f = request.files[key]
                    p = os.path.join(updir, f"{key}{_ext(f.filename)}")
                    f.save(p)
                    photos.append(p)

        settings = {
            "session_id": sid,
            "uid": uid,
            "prefix": prefix,
            "alert_text": alert_text,
            "cookies": cookies,
            "photos": photos,
            "rotation_mode": rotation_mode,
        }

        try:
            save_session(sid, settings)
        except Exception as e:
            return jsonify({"error": f"Save fail: {e}"}), 500

        ok = bot_manager.start(settings)
        if not ok:
            delete_session(sid)
            return jsonify({"error": "Bot start fail (limit/duplicate)"}), 500

        return jsonify({"session_id": sid, "status": "started", "photos": len(photos)})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/stop/<sid>", methods=["POST"])
@login_required
def api_stop(sid):
    ok = bot_manager.stop(sid)
    if ok:
        delete_session(sid)
    return jsonify({"status": "stopped" if ok else "not_found"})


@app.route("/api/status/<sid>")
@login_required
def api_status(sid):
    return jsonify(bot_manager.status(sid))


@app.route("/api/command/<sid>", methods=["POST"])
@login_required
def api_command(sid):
    data = request.json or {}
    cmd = (data.get("cmd") or "").strip()
    thread_id = data.get("thread_id")
    if not cmd:
        return jsonify({"ok": False, "error": "empty"}), 400
    ok = bot_manager.send_command(sid, cmd, thread_id)
    return jsonify({"ok": ok})


@app.route("/api/photos/<sid>", methods=["POST"])
@login_required
def api_add_photos(sid):
    inst = bot_manager.get(sid)
    if not inst:
        return jsonify({"ok": False, "error": "not running"}), 404

    files = request.files.getlist("photos") or []
    files = [f for f in files if f and f.filename]
    if not files:
        return jsonify({"ok": False, "error": "no files"}), 400

    current = len(inst._photos())
    if current + len(files) > MAX_PHOTOS:
        return jsonify({"ok": False, "error": f"Max {MAX_PHOTOS} photos"}), 400

    updir = os.path.join(UPLOADS_DIR, sid)
    os.makedirs(updir, exist_ok=True)
    saved = []
    for i, f in enumerate(files):
        p = os.path.join(updir, f"extra_{int(time.time())}_{i}{_ext(f.filename)}")
        f.save(p)
        saved.append(p)

    inst.add_photos(saved)
    try:
        save_session(sid, inst.s)
    except Exception:
        pass
    return jsonify({"ok": True, "added": len(saved), "total": len(inst._photos())})


@app.route("/api/photos/<sid>/<filename>", methods=["DELETE"])
@login_required
def api_delete_photo(sid, filename):
    inst = bot_manager.get(sid)
    if not inst:
        return jsonify({"ok": False, "error": "not running"}), 404
    safe_name = os.path.basename(filename)
    path = os.path.join(UPLOADS_DIR, sid, safe_name)
    if not os.path.exists(path):
        return jsonify({"ok": False, "error": "not found"}), 404
    ok = inst.remove_photo(path)
    if ok:
        try:
            os.remove(path)
        except Exception:
            pass
        try:
            save_session(sid, inst.s)
        except Exception:
            pass
    return jsonify({"ok": ok})


@app.route("/api/rotation/<sid>", methods=["POST"])
@login_required
def api_rotation(sid):
    inst = bot_manager.get(sid)
    if not inst:
        return jsonify({"ok": False, "error": "not running"}), 404
    data = request.json or {}
    mode = data.get("mode")
    if mode not in PHOTO_ROTATION_MODES:
        return jsonify({"ok": False, "error": "bad mode"}), 400
    inst.set_rotation(mode)
    try:
        save_session(sid, inst.s)
    except Exception:
        pass
    return jsonify({"ok": True, "mode": mode})


@app.route("/api/sessions")
@login_required
def api_sessions():
    return jsonify({
        "live": bot_manager.list_all(),
        "stored": list_sessions(),
    })


@app.route("/api/restore/<sid>", methods=["POST"])
@login_required
def api_restore(sid):
    if bot_manager.has(sid):
        return jsonify({"ok": True, "message": "already running"})
    payload = load_session(sid)
    if not payload:
        return jsonify({"ok": False, "error": "not found"}), 404
    ok = bot_manager.start(payload)
    return jsonify({"ok": ok})


@app.route("/uploads/<path:path>")
@login_required
def serve_upload(path):
    return send_from_directory(UPLOADS_DIR, path)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
