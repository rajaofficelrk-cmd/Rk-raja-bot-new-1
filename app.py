# app.py
import os
import uuid
import time
import json
import traceback
from functools import wraps
from flask import (
    Flask,
    request,
    render_template,
    jsonify,
    redirect,
    url_for,
    session,
    send_from_directory,
)
from config import (
    SECRET_KEY,
    APP_PASSWORD,
    UPLOADS_DIR,
    SESSIONS_DIR,
    MODULES_DIR,
    DEFAULT_ALERT_TEXT,
    DEFAULT_PREFIX,
    MAX_PHOTOS,
    PHOTO_ROTATION_MODES,
    DEFAULT_ROTATION_MODE,
)
from utils import (
    normalize_cookies,
    save_session,
    load_session,
    delete_session,
    list_sessions,
    ensure_dirs,
)
from bot_manager import bot_manager, extract_all_cookies

app = Flask(__name__)
app.secret_key = SECRET_KEY
ensure_dirs()
os.makedirs(UPLOADS_DIR, exist_ok=True)
os.makedirs(MODULES_DIR, exist_ok=True)
os.makedirs(SESSIONS_DIR, exist_ok=True)


@app.errorhandler(Exception)
def handle_error(e):
    tb = traceback.format_exc()
    print(tb, flush=True)
    return f"<pre style='color:#ff5c8a;background:#0a0a14;padding:20px;'>{tb}</pre>", 500


def login_required(f):
    @wraps(f)
    def wrapper(*a, **kw):
        if not session.get("authed"):
            return redirect(url_for("login"))
        return f(*a, **kw)
    return wrapper


def _ext(name):
    return "." + name.rsplit(".", 1)[1].lower() if "." in name else ".jpg"


def _safe_name(name):
    cleaned = "".join(c for c in name if c.isalnum() or c in "_-").strip()
    return cleaned.lower()


@app.route("/healthz")
def healthz():
    return "ok", 200


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        if request.form.get("password") == APP_PASSWORD:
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
        payload = load_session(sid)
        if payload:
            bot_manager.start(payload)
        else:
            return redirect(url_for("index"))
    return render_template("dashboard.html", session_id=sid)


# ============ START BOT (APPSTATE + ALL COOKIES) ============
@app.route("/api/start", methods=["POST"])
@login_required
def api_start():
    try:
        uid = (request.form.get("uid") or "").strip()
        prefix = (request.form.get("prefix") or DEFAULT_PREFIX).strip()
        alert = (request.form.get("alert_text") or DEFAULT_ALERT_TEXT).strip()
        cookies_raw = (request.form.get("cookies") or "").strip()
        appstate_raw = (request.form.get("appstate") or "").strip()
        rot = (request.form.get("rotation_mode") or DEFAULT_ROTATION_MODE).strip()

        # Optional uploaded appstate file
        appstate_file = request.files.get("appstate_file")
        if appstate_file and appstate_file.filename:
            try:
                file_content = appstate_file.read().decode("utf-8", errors="ignore").strip()
                if file_content:
                    appstate_raw = file_content
            except Exception:
                pass

        # Fallback: appstate.json on disk
        if not appstate_raw:
            for candidate_path in [
                os.path.join(os.path.dirname(os.path.abspath(__file__)), "appstate.json"),
                os.path.join(SESSIONS_DIR, "appstate.json"),
            ]:
                if os.path.isfile(candidate_path):
                    try:
                        with open(candidate_path, "r", encoding="utf-8", errors="ignore") as af:
                            appstate_raw = af.read().strip()
                        if appstate_raw:
                            break
                    except Exception:
                        pass

        if not cookies_raw and not appstate_raw:
            return jsonify({"error": "Cookies ya Appstate zaroori hai"}), 400

        cookies = extract_all_cookies(cookies_raw) or normalize_cookies(cookies_raw)
        appstate_cookies = extract_all_cookies(appstate_raw)

        if not cookies and not appstate_cookies:
            return jsonify({"error": "Cookies/Appstate invalid (c_user + xs chahiye)"}), 400

        active_cookies = appstate_cookies or cookies
        if not uid:
            uid = str(active_cookies.get("c_user") or "").strip()
        if not uid:
            return jsonify({"error": "Admin UID ya c_user zaroori hai"}), 400

        sid = uuid.uuid4().hex[:10]
        updir = os.path.join(UPLOADS_DIR, sid)
        os.makedirs(updir, exist_ok=True)
        photos = []
        for i, f in enumerate(request.files.getlist("photos") or []):
            if f and f.filename:
                p = os.path.join(updir, f"photo_{int(time.time())}_{i}{_ext(f.filename)}")
                f.save(p)
                photos.append(p)

        settings = {
            "session_id": sid,
            "uid": uid,
            "prefix": prefix or "!",
            "alert_text": alert,
            "cookies": cookies or active_cookies,
            "appstate": appstate_raw or None,
            "photos": photos,
            "rotation_mode": rot if rot in PHOTO_ROTATION_MODES else DEFAULT_ROTATION_MODE,
        }
        save_session(sid, settings)
        if not bot_manager.start(settings):
            delete_session(sid)
            return jsonify({"error": "Start fail"}), 500
        return jsonify({"session_id": sid, "photos": len(photos)})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/api/stop/<sid>", methods=["POST"])
@login_required
def api_stop(sid):
    ok = bot_manager.stop(sid)
    if ok:
        delete_session(sid)
    return jsonify({"ok": ok})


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
    return jsonify({"ok": bot_manager.send_command(sid, cmd, thread_id=thread_id)})


# ============ PHOTOS ============
@app.route("/api/photos/<sid>", methods=["POST"])
@login_required
def api_add_photos(sid):
    inst = bot_manager.get(sid)
    if not inst:
        return jsonify({"ok": False}), 404
    updir = os.path.join(UPLOADS_DIR, sid)
    os.makedirs(updir, exist_ok=True)
    saved = []
    for i, f in enumerate(request.files.getlist("photos") or []):
        if f and f.filename:
            p = os.path.join(updir, f"extra_{int(time.time())}_{i}{_ext(f.filename)}")
            f.save(p)
            saved.append(p)
    inst.add_photos(saved)
    return jsonify({"ok": True, "added": len(saved)})


@app.route("/api/photos/<sid>/<name>", methods=["DELETE"])
@login_required
def api_del_photo(sid, name):
    inst = bot_manager.get(sid)
    if not inst:
        return jsonify({"ok": False}), 404
    path = os.path.join(UPLOADS_DIR, sid, os.path.basename(name))
    ok = inst.remove_photo(path)
    if ok and os.path.exists(path):
        os.remove(path)
    return jsonify({"ok": ok})


@app.route("/api/rotation/<sid>", methods=["POST"])
@login_required
def api_rotation(sid):
    inst = bot_manager.get(sid)
    if not inst:
        return jsonify({"ok": False}), 404
    return jsonify({"ok": inst.set_rotation((request.json or {}).get("mode"))})


# ============ SESSIONS ============
@app.route("/api/sessions")
@login_required
def api_sessions():
    return jsonify({"live": bot_manager.list_all(), "stored": list_sessions()})


@app.route("/api/restore/<sid>", methods=["POST"])
@login_required
def api_restore(sid):
    if bot_manager.has(sid):
        return jsonify({"ok": True})
    payload = load_session(sid)
    if not payload:
        return jsonify({"ok": False}), 404
    return jsonify({"ok": bot_manager.start(payload)})


# ============ TXT MODULES (NO CUSTOM NAME OPTION) ============
@app.route("/api/upload_txt", methods=["POST"])
@login_required
def api_upload_txt():
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"ok": False, "error": "File select karo"}), 400

    base_filename = os.path.basename(f.filename)
    stem, ext = os.path.splitext(base_filename)
    if ext.lower() != ".txt":
        return jsonify({"ok": False, "error": "Sirf .txt file upload karo"}), 400

    safe = _safe_name(stem)
    if not safe:
        return jsonify({"ok": False, "error": "Invalid file name"}), 400
    if len(safe) > 40:
        safe = safe[:40]

    try:
        content = f.read().decode("utf-8", errors="ignore")
    except Exception as e:
        return jsonify({"ok": False, "error": f"read fail: {e}"}), 400
    if not content.strip():
        return jsonify({"ok": False, "error": "file khali hai"}), 400

    os.makedirs(MODULES_DIR, exist_ok=True)
    path = os.path.join(MODULES_DIR, f"{safe}.txt")
    with open(path, "w", encoding="utf-8") as out:
        out.write(content)
    cnt = sum(1 for l in content.splitlines() if l.strip() and not l.strip().startswith("#"))
    return jsonify({"ok": True, "name": safe, "filename": f"{safe}.txt", "lines": cnt})


@app.route("/api/txt_modules")
@login_required
def api_txt_modules():
    items = []
    if os.path.isdir(MODULES_DIR):
        for f in sorted(os.listdir(MODULES_DIR)):
            if f.endswith(".txt"):
                p = os.path.join(MODULES_DIR, f)
                try:
                    with open(p, "r", encoding="utf-8") as fh:
                        cnt = sum(1 for l in fh if l.strip() and not l.strip().startswith("#"))
                    items.append({"name": f[:-4], "count": cnt})
                except Exception:
                    items.append({"name": f[:-4], "count": 0})
    return jsonify({"modules": items})


@app.route("/api/txt/<name>", methods=["DELETE"])
@login_required
def api_del_txt(name):
    safe = _safe_name(os.path.basename(name))
    if not safe:
        return jsonify({"ok": False}), 400
    path = os.path.join(MODULES_DIR, f"{safe}.txt")
    if os.path.exists(path):
        try:
            os.remove(path)
            return jsonify({"ok": True})
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500
    return jsonify({"ok": False, "error": "not found"}), 404


@app.route("/uploads/<path:path>")
@login_required
def serve_upload(path):
    return send_from_directory(UPLOADS_DIR, path)


# Auto-restore saved sessions on startup if enabled
if os.environ.get("AUTO_RESTORE_SESSIONS", "1") == "1":
    try:
        for item in list_sessions() or []:
            sid_item = item.get("session_id") if isinstance(item, dict) else str(item)
            if sid_item and not bot_manager.has(sid_item):
                payload = load_session(sid_item)
                if payload:
                    bot_manager.start(payload)
    except Exception as _restore_err:
        print(f"[app] auto-restore skipped: {_restore_err}", flush=True)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
