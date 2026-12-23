import os
import shutil
import sqlite3

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "waste.db")

# Records older than session tracking are grouped into one session per burst:
# a silence longer than this starts a new "imported" session.
LEGACY_GAP_SECONDS = 10 * 60


def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def _columns(conn, table):
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}


def init_db():
    existed = os.path.exists(DB_PATH)
    conn = get_db()

    # Keep a copy of the old database before changing its structure.
    if existed:
        cols = _columns(conn, "detections")
        backup = DB_PATH + ".bak"
        if cols and "session_id" not in cols and not os.path.exists(backup):
            shutil.copy2(DB_PATH, backup)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    # One row per Start -> Stop run.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            ended_at TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS detections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            session_id INTEGER,
            class_name TEXT NOT NULL,
            confidence REAL,
            weight_grams REAL,
            detected_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS energy_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            session_id INTEGER,
            weight_grams REAL,
            thermal_mj REAL,
            total_kwh REAL,
            electricity_kwh REAL,
            useful_heat_kwh REAL,
            source TEXT,
            logged_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # Upgrade tables created by the earlier version.
    for table, column in (("detections", "session_id"),
                          ("energy_logs", "session_id"),
                          ("energy_logs", "user_id")):
        if column not in _columns(conn, table):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} INTEGER")

    _import_legacy(conn)
    conn.commit()
    conn.close()


def _import_legacy(conn):
    """Attach rows that have no session to 'imported' sessions."""
    users = [r["id"] for r in conn.execute("SELECT id FROM users")]
    # Old energy logs did not record a user. They can only be assigned
    # safely when there is exactly one account.
    if len(users) == 1:
        conn.execute("UPDATE energy_logs SET user_id = ? WHERE user_id IS NULL",
                     (users[0],))

    rows = conn.execute("""
        SELECT 'detections' AS tbl, id, user_id, detected_at AS ts,
               CAST(strftime('%s', detected_at) AS INTEGER) AS epoch
          FROM detections WHERE session_id IS NULL AND user_id IS NOT NULL
        UNION ALL
        SELECT 'energy_logs', id, user_id, logged_at,
               CAST(strftime('%s', logged_at) AS INTEGER)
          FROM energy_logs WHERE session_id IS NULL AND user_id IS NOT NULL
        ORDER BY user_id, epoch
    """).fetchall()

    sid, prev = None, None
    for r in rows:
        if (prev is None or r["user_id"] != prev["user_id"]
                or r["epoch"] - prev["epoch"] > LEGACY_GAP_SECONDS):
            sid = conn.execute(
                "INSERT INTO sessions (user_id, started_at, ended_at) VALUES (?,?,?)",
                (r["user_id"], r["ts"], r["ts"]),
            ).lastrowid
        else:
            conn.execute("UPDATE sessions SET ended_at = ? WHERE id = ?", (r["ts"], sid))
        conn.execute(f"UPDATE {r['tbl']} SET session_id = ? WHERE id = ?", (sid, r["id"]))
        prev = r


def close_orphan_sessions():
    """Close sessions left open by a crash or server restart."""
    conn = get_db()
    conn.execute("""
        UPDATE sessions SET ended_at = COALESCE(
            (SELECT MAX(t) FROM (
                SELECT detected_at AS t FROM detections WHERE session_id = sessions.id
                UNION ALL
                SELECT logged_at FROM energy_logs WHERE session_id = sessions.id)),
            started_at)
        WHERE ended_at IS NULL
    """)
    conn.commit()
    conn.close()


if __name__ == "__main__":
    init_db()
    print("Database initialized.")
