"""Session and overall statistics."""
from calorify_worker import compute_energy
from database import get_db

# How a session's waste weight is derived from its sensor readings.
#   "peak" - the sensor reports the total weight in the bin (default).
#   "sum"  - every new reading is a separate batch of waste.
WEIGHT_MODE = "peak"

_AGG = {"peak": "MAX", "sum": "SUM"}[WEIGHT_MODE]


def _energy_fields(weight_grams):
    e = compute_energy(weight_grams or 0.0)
    return {k: e[k] for k in ("weight_grams", "weight_kg", "thermal_mj",
                              "total_kwh", "electricity_kwh", "useful_heat_kwh")}


def list_sessions(user_id, session_id=None):
    """Newest first. Pass session_id to fetch just one (empty list if not yours)."""
    sql = f"""
        SELECT s.id, s.started_at, s.ended_at,
          CAST(strftime('%s', COALESCE(s.ended_at, 'now')) AS INTEGER)
            - CAST(strftime('%s', s.started_at) AS INTEGER) AS duration,
          (SELECT COUNT(*) FROM detections d WHERE d.session_id = s.id) AS detections,
          (SELECT AVG(confidence) FROM detections d WHERE d.session_id = s.id) AS avg_conf,
          (SELECT class_name FROM detections d WHERE d.session_id = s.id
             GROUP BY class_name ORDER BY COUNT(*) DESC, class_name LIMIT 1) AS top_class,
          (SELECT {_AGG}(weight_grams) FROM energy_logs e WHERE e.session_id = s.id) AS weight
        FROM sessions s WHERE s.user_id = ?
    """
    args = [user_id]
    if session_id is not None:
        sql += " AND s.id = ?"
        args.append(session_id)
    sql += " ORDER BY s.started_at DESC, s.id DESC"

    conn = get_db()
    rows = [dict(r) for r in conn.execute(sql, args)]
    conn.close()
    for r in rows:
        r.update(_energy_fields(r.pop("weight")))
    return rows


def class_breakdown(user_id, session_id=None):
    sql = ("SELECT class_name, COUNT(*) AS count, AVG(confidence) AS avg_conf "
           "FROM detections WHERE user_id = ?")
    args = [user_id]
    if session_id is not None:
        sql += " AND session_id = ?"
        args.append(session_id)
    sql += " GROUP BY class_name ORDER BY count DESC, class_name"
    conn = get_db()
    rows = [dict(r) for r in conn.execute(sql, args)]
    conn.close()
    return rows


def overall(sessions, breakdown):
    """Totals across sessions. Energy is the sum of each session's estimate."""
    total = _energy_fields(sum(s["weight_grams"] for s in sessions))
    count = sum(s["detections"] for s in sessions)
    weighted = sum((s["avg_conf"] or 0) * s["detections"] for s in sessions)
    total.update(
        sessions=len(sessions),
        detections=count,
        duration=sum(s["duration"] for s in sessions),
        avg_conf=weighted / count if count else None,
        top_class=breakdown[0]["class_name"] if breakdown else None,
    )
    return total
