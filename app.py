import atexit
import hmac
import os
import multiprocessing
import secrets
import threading
import time
from datetime import datetime, timezone
from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, jsonify, abort
)
from werkzeug.security import generate_password_hash, check_password_hash
from database import get_db, init_db, close_orphan_sessions
import stats

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "waste-mgmt-secret-key-2025")

# ------------------------------------------------------------------
# The current run. There is one camera, so only one session at a time.
# ------------------------------------------------------------------
run_lock = threading.RLock()
run = None              # dict while a session is active, else None
pending_manual = None   # manual weight entered while stopped

init_db()
# Worker processes re-import this file on Windows/macOS; only the server
# process may close sessions left over from a previous launch.
if multiprocessing.current_process().name == "MainProcess":
    close_orphan_sessions()


def utc_text(ts=None):
    """Same format as SQLite's CURRENT_TIMESTAMP."""
    return datetime.fromtimestamp(ts or time.time(), timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


# ------------------------------------------------------------------
# Process management
# ------------------------------------------------------------------
def start_processes(user_id):
    """Start the workers and open a new session. Call with run_lock held."""
    global run, pending_manual
    from detector import run_detector
    from calorify_worker import run_calorify

    # Fresh queues each run, so nothing leaks from the previous session.
    detection_queue = multiprocessing.Queue()
    energy_queue = multiprocessing.Queue()
    manual_queue = multiprocessing.Queue()
    stop_event = multiprocessing.Event()
    if pending_manual is not None:
        manual_queue.put(pending_manual)
        pending_manual = None

    detector_proc = multiprocessing.Process(
        target=run_detector, args=(detection_queue, stop_event), daemon=True)
    calorify_proc = multiprocessing.Process(
        target=run_calorify, args=(energy_queue, stop_event, manual_queue), daemon=True)
    detector_proc.start()
    calorify_proc.start()

    conn = get_db()
    sid = conn.execute("INSERT INTO sessions (user_id, started_at) VALUES (?,?)",
                       (user_id, utc_text())).lastrowid
    conn.commit()
    conn.close()

    run = {
        "session_id": sid, "user_id": user_id, "stop_event": stop_event,
        "detector": detector_proc, "calorify": calorify_proc,
        "detection_queue": detection_queue, "energy_queue": energy_queue,
        "manual_queue": manual_queue, "energy": None, "detections": [],
    }
    print(f"[APP] Session {sid} started.")


def drain_queues():
    """Move worker output into the database. Call with run_lock held."""
    if run is None:
        return
    conn = get_db()
    try:
        while not run["energy_queue"].empty():
            item = run["energy_queue"].get(timeout=0.5)
            run["energy"] = item
            conn.execute(
                """INSERT INTO energy_logs
                   (user_id, session_id, weight_grams, thermal_mj, total_kwh,
                    electricity_kwh, useful_heat_kwh, source, logged_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (run["user_id"], run["session_id"], item["weight_grams"],
                 item["thermal_mj"], item["total_kwh"], item["electricity_kwh"],
                 item["useful_heat_kwh"], item["source"], utc_text(item["timestamp"])))

        while not run["detection_queue"].empty():
            det = run["detection_queue"].get(timeout=0.5)
            run["detections"] = (run["detections"] + [det])[-50:]
            conn.execute(
                """INSERT INTO detections
                   (user_id, session_id, class_name, confidence, detected_at)
                   VALUES (?,?,?,?,?)""",
                (run["user_id"], run["session_id"], det["class_name"],
                 det["confidence"], utc_text(det["timestamp"])))
        conn.commit()
    except Exception as e:
        print("[APP] Could not save worker data:", e)
    finally:
        conn.close()


def stop_processes():
    """Stop the workers and close the session."""
    global run
    with run_lock:
        if run is None:
            return
        run["stop_event"].set()
        procs = (run["detector"], run["calorify"])
        deadline = time.time() + 5
        while any(p.is_alive() for p in procs) and time.time() < deadline:
            drain_queues()      # keep pipes empty so workers can exit
            time.sleep(0.1)
        drain_queues()
        for p in procs:
            if p.is_alive():
                p.terminate()
        conn = get_db()
        conn.execute("UPDATE sessions SET ended_at = ? WHERE id = ?",
                     (utc_text(), run["session_id"]))
        conn.commit()
        conn.close()
        print(f"[APP] Session {run['session_id']} ended.")
        run = None


def monitor():
    """Save data every second, even when no browser page is open."""
    while True:
        time.sleep(1)
        try:
            with run_lock:
                if run is None:
                    continue
                drain_queues()
                # Both workers exit on their own when Q is pressed in the video window.
                if not run["detector"].is_alive() and not run["calorify"].is_alive():
                    stop_processes()
        except Exception as e:
            print("[APP] Monitor error:", e)


if multiprocessing.current_process().name == "MainProcess":
    threading.Thread(target=monitor, daemon=True).start()
    atexit.register(stop_processes)


# ------------------------------------------------------------------
# Login and request protection
# ------------------------------------------------------------------
def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


app.jinja_env.globals["csrf_token"] = csrf_token


@app.before_request
def check_csrf():
    """Stops other websites from deleting or starting things on your behalf."""
    protected = request.path.startswith(("/api/", "/session"))
    if request.method == "POST" and protected:
        sent = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token", "")
        if not hmac.compare_digest(sent.encode(), session.get("csrf", "").encode() or b"-"):
            abort(400, "Page expired. Reload and try again.")


@app.template_filter("duration")
def format_duration(seconds):
    h, rem = divmod(max(int(seconds or 0), 0), 3600)
    m, s = divmod(rem, 60)
    return f"{h}h {m}m" if h else f"{m}m {s}s" if m else f"{s}s"


# ------------------------------------------------------------------
# Routes
# ------------------------------------------------------------------
@app.route("/")
def home():
    return render_template("home.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        if not username or not password:
            flash("Username and password required.", "error")
            return redirect(url_for("register"))
        conn = get_db()
        try:
            conn.execute(
                "INSERT INTO users (username, password) VALUES (?, ?)",
                (username, generate_password_hash(password)),
            )
            conn.commit()
            flash("Registration successful. Please login.", "success")
            return redirect(url_for("login"))
        except Exception:
            flash("Username already exists.", "error")
        finally:
            conn.close()
    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        conn = get_db()
        row = conn.execute(
            "SELECT * FROM users WHERE username = ?", (username,)
        ).fetchone()
        conn.close()
        if row and check_password_hash(row["password"], password):
            session["user_id"] = row["id"]
            session["username"] = row["username"]
            flash("Logged in successfully.", "success")
            return redirect(url_for("dashboard"))
        flash("Invalid credentials.", "error")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("Logged out.", "success")
    return redirect(url_for("home"))


@app.route("/dashboard")
def dashboard():
    uid = session.get("user_id")
    if not uid:
        return redirect(url_for("login"))
    with run_lock:
        drain_queues()
        active_id = run["session_id"] if run else None
    sessions = stats.list_sessions(uid)
    breakdown = stats.class_breakdown(uid)
    return render_template(
        "dashboard.html",
        sessions=sessions,
        breakdown=breakdown,
        total=stats.overall(sessions, breakdown),
        chart_sessions=sessions[:12][::-1],
        active_id=active_id,
        weight_mode=stats.WEIGHT_MODE,
    )


@app.route("/session/<int:sid>")
def session_view(sid):
    uid = session.get("user_id")
    if not uid:
        return redirect(url_for("login"))
    with run_lock:
        drain_queues()
        active_id = run["session_id"] if run else None
    found = stats.list_sessions(uid, sid)
    if not found:
        abort(404)
    conn = get_db()
    detections = conn.execute(
        "SELECT * FROM detections WHERE session_id = ? ORDER BY detected_at DESC, id DESC",
        (sid,)).fetchall()
    readings = conn.execute(
        "SELECT * FROM energy_logs WHERE session_id = ? ORDER BY logged_at DESC, id DESC",
        (sid,)).fetchall()
    conn.close()
    return render_template(
        "session.html", s=found[0], detections=detections, readings=readings,
        breakdown=stats.class_breakdown(uid, sid), active=sid == active_id,
        weight_mode=stats.WEIGHT_MODE)


def delete_sessions(conn, ids):
    for sid in ids:
        conn.execute("DELETE FROM detections WHERE session_id = ?", (sid,))
        conn.execute("DELETE FROM energy_logs WHERE session_id = ?", (sid,))
        conn.execute("DELETE FROM sessions WHERE id = ?", (sid,))


@app.route("/session/<int:sid>/delete", methods=["POST"])
def session_delete(sid):
    uid = session.get("user_id")
    if not uid:
        return redirect(url_for("login"))
    with run_lock:
        if run and run["session_id"] == sid:
            flash("This session is still running. Stop it before deleting.", "error")
            return redirect(url_for("dashboard"))
        conn = get_db()
        owned = conn.execute("SELECT id FROM sessions WHERE id = ? AND user_id = ?",
                             (sid, uid)).fetchone()
        if not owned:
            conn.close()
            abort(404)
        delete_sessions(conn, [sid])
        conn.commit()
        conn.close()
    flash(f"Session #{sid} deleted.", "success")
    return redirect(url_for("dashboard"))


@app.route("/sessions/delete_all", methods=["POST"])
def sessions_delete_all():
    uid = session.get("user_id")
    if not uid:
        return redirect(url_for("login"))
    with run_lock:
        if run and run["user_id"] == uid:
            flash("A session is still running. Stop it before deleting all.", "error")
            return redirect(url_for("dashboard"))
        conn = get_db()
        ids = [r["id"] for r in conn.execute(
            "SELECT id FROM sessions WHERE user_id = ?", (uid,))]
        delete_sessions(conn, ids)
        # Also remove any of this user's records that are not in a session.
        conn.execute("DELETE FROM detections WHERE user_id = ?", (uid,))
        conn.execute("DELETE FROM energy_logs WHERE user_id = ?", (uid,))
        conn.commit()
        conn.close()
    flash(f"Deleted all history ({len(ids)} sessions).", "success")
    return redirect(url_for("dashboard"))


@app.route("/main")
def main_page():
    if not session.get("user_id"):
        return redirect(url_for("login"))
    return render_template("main.html", weight_mode=stats.WEIGHT_MODE)


# ------------------------------------------------------------------
# API endpoints for main page
# ------------------------------------------------------------------
@app.route("/api/start", methods=["POST"])
def api_start():
    uid = session.get("user_id")
    if not uid:
        return jsonify({"error": "Not logged in"}), 401
    with run_lock:
        if run is not None:
            if run["user_id"] != uid:
                return jsonify({"error": "The camera is in use by another user"}), 409
        else:
            start_processes(uid)
    return jsonify({"status": "started"})


@app.route("/api/stop", methods=["POST"])
def api_stop():
    uid = session.get("user_id")
    if not uid:
        return jsonify({"error": "Not logged in"}), 401
    with run_lock:
        if run is not None and run["user_id"] != uid:
            return jsonify({"error": "Another user's session is running"}), 403
        sid = run["session_id"] if run else None
        stop_processes()
    return jsonify({"status": "stopped", "session_id": sid})


@app.route("/api/status")
def api_status():
    uid = session.get("user_id")
    if not uid:
        return jsonify({"error": "Not logged in"}), 401
    with run_lock:
        drain_queues()
        mine = run is not None and run["user_id"] == uid
        payload = {
            "running": mine,
            "busy": run is not None and not mine,
            "camera": mine and run["detector"].is_alive(),
            "energy": run["energy"] if mine else None,
            "recent_detections": run["detections"][-12:][::-1] if mine else [],
        }
        sid = run["session_id"] if mine else None

    sessions = stats.list_sessions(uid)
    payload["overall"] = stats.overall(sessions, stats.class_breakdown(uid))
    payload["session"] = next((s for s in sessions if s["id"] == sid), None)
    payload["breakdown"] = stats.class_breakdown(uid, sid) if sid else []
    return jsonify(payload)


@app.route("/api/manual_weight", methods=["POST"])
def api_manual_weight():
    global pending_manual
    uid = session.get("user_id")
    if not uid:
        return jsonify({"error": "Not logged in"}), 401
    data = request.get_json(silent=True) or {}
    try:
        weight = float(data.get("weight", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid weight"}), 400
    if not 0 < weight < 1e9:
        return jsonify({"error": "Weight must be a positive number"}), 400
    with run_lock:
        if run is None:
            pending_manual = weight
        elif run["user_id"] == uid:
            run["manual_queue"].put(weight)
        else:
            return jsonify({"error": "Another user's session is running"}), 403
    return jsonify({"status": "queued", "weight": weight, "running": run is not None})


# ------------------------------------------------------------------
if __name__ == "__main__":
    try:
        app.run(host="0.0.0.0", port=5000, debug=False)
    finally:
        stop_processes()
