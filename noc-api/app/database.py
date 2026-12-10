"""SQLite persistence for incidents.

We use the standard library ``sqlite3`` module on purpose: it keeps this
student project easy to read and needs no ORM. The database file lives on a
Docker volume (``/data/noc.db``) so it survives container restarts.
"""

import json
import logging
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Optional

from .config import settings
from .utils import human_duration, seconds_between, utc_now_iso

logger = logging.getLogger(__name__)

# SLA targets used by the dashboard and /stats.
#   P1 must be resolved within 1 hour, P2 within 4 hours.
SLA_SECONDS = {"P1": 3600, "P2": 4 * 3600}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    dedupe_key    TEXT    NOT NULL,
    source        TEXT    NOT NULL,
    alert_name    TEXT    NOT NULL DEFAULT '',
    host          TEXT    NOT NULL DEFAULT 'unknown',
    severity      TEXT    NOT NULL DEFAULT 'P3',
    status        TEXT    NOT NULL DEFAULT 'open',
    summary       TEXT    NOT NULL DEFAULT '',
    ai_diagnosis  TEXT,
    detected_at   TEXT    NOT NULL,
    starts_at     TEXT,
    resolved_at   TEXT,
    raw_payload   TEXT
);
CREATE INDEX IF NOT EXISTS idx_incidents_status ON incidents(status);
CREATE INDEX IF NOT EXISTS idx_incidents_dedupe ON incidents(dedupe_key, status);
CREATE INDEX IF NOT EXISTS idx_incidents_detected ON incidents(detected_at DESC);
"""


@contextmanager
def _db():
    """Open a connection, commit on success and always close it."""
    path = Path(settings.database_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(path), timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    """Create the database file and tables if they do not exist yet."""
    with _db() as conn:
        # WAL lets the API read while the Telegram bot writes (and vice versa).
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.executescript(_SCHEMA)
    logger.info("SQLite initialised at %s", settings.database_path)


def ping() -> bool:
    """Return True when the database file can be opened and queried."""
    try:
        with _db() as conn:
            conn.execute("SELECT 1").fetchone()
        return True
    except sqlite3.Error:
        logger.exception("Database ping failed")
        return False


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


def _enrich(row: dict[str, Any], now_iso: Optional[str] = None) -> dict[str, Any]:
    """Add computed fields used by the dashboard: MTTD, MTTR, SLA breach."""
    now = now_iso or utc_now_iso()
    incident = dict(row)

    duration = seconds_between(incident.get("detected_at"), incident.get("resolved_at") or now)
    mttd = seconds_between(incident.get("starts_at"), incident.get("detected_at"))

    limit = SLA_SECONDS.get(incident.get("severity", ""))
    breach = limit is not None and duration is not None and duration > limit

    incident["duration_seconds"] = duration
    incident["duration_human"] = human_duration(duration)
    incident["mttd_seconds"] = mttd
    incident["mttd_human"] = human_duration(mttd)
    incident["sla_limit_seconds"] = limit
    incident["sla_breach"] = bool(breach)
    return incident


def insert_incident(
    *,
    source: str,
    alert_name: str,
    host: str,
    severity: str,
    summary: str,
    dedupe_key: str,
    ai_diagnosis: Optional[str] = None,
    starts_at: Optional[str] = None,
    raw_payload: Optional[dict] = None,
    status: str = "open",
) -> dict[str, Any]:
    """Insert a new incident and return it (with computed fields)."""
    now = utc_now_iso()
    resolved_at = now if status == "resolved" else None
    raw_text = json.dumps(raw_payload, default=str)[:20000] if raw_payload is not None else None

    with _db() as conn:
        cursor = conn.execute(
            """
            INSERT INTO incidents (
                dedupe_key, source, alert_name, host, severity, status, summary,
                ai_diagnosis, detected_at, starts_at, resolved_at, raw_payload
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                dedupe_key,
                source,
                alert_name,
                host,
                severity,
                status,
                summary,
                ai_diagnosis,
                now,
                starts_at,
                resolved_at,
                raw_text,
            ),
        )
        row = conn.execute("SELECT * FROM incidents WHERE id = ?", (cursor.lastrowid,)).fetchone()

    logger.info("Inserted incident #%s %s/%s (%s)", row["id"], source, alert_name, severity)
    return _enrich(_row_to_dict(row), now)


def update_incident(incident_id: int, **fields: Any) -> Optional[dict[str, Any]]:
    """Update a whitelisted set of columns and return the updated incident."""
    allowed = {"summary", "severity", "status", "ai_diagnosis", "resolved_at", "starts_at"}
    updates = {key: value for key, value in fields.items() if key in allowed}
    if not updates:
        return get_incident(incident_id)

    assignments = ", ".join(f"{name} = ?" for name in updates)
    values = list(updates.values()) + [incident_id]

    with _db() as conn:
        conn.execute(f"UPDATE incidents SET {assignments} WHERE id = ?", values)
        row = conn.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()

    return _enrich(_row_to_dict(row)) if row else None


def find_open_incident(dedupe_key: str) -> Optional[dict[str, Any]]:
    """Find an already-open incident for the same alert (prevents duplicates)."""
    with _db() as conn:
        row = conn.execute(
            "SELECT * FROM incidents WHERE dedupe_key = ? AND status = 'open' ORDER BY id DESC LIMIT 1",
            (dedupe_key,),
        ).fetchone()
    return _enrich(_row_to_dict(row)) if row else None


def resolve_open_incident(dedupe_key: str) -> Optional[dict[str, Any]]:
    """Mark the open incident for this key as resolved, returning it."""
    now = utc_now_iso()
    with _db() as conn:
        row = conn.execute(
            "SELECT * FROM incidents WHERE dedupe_key = ? AND status = 'open' ORDER BY id DESC LIMIT 1",
            (dedupe_key,),
        ).fetchone()
        if row is None:
            return None
        conn.execute(
            "UPDATE incidents SET status = 'resolved', resolved_at = ? WHERE id = ?",
            (now, row["id"]),
        )
        updated = conn.execute("SELECT * FROM incidents WHERE id = ?", (row["id"],)).fetchone()

    return _enrich(_row_to_dict(updated), now)


def get_incident(incident_id: int) -> Optional[dict[str, Any]]:
    """Fetch one incident by database id."""
    with _db() as conn:
        row = conn.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
    return _enrich(_row_to_dict(row)) if row else None


def list_incidents(
    *,
    status: Optional[str] = None,
    severity: Optional[str] = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Return incidents newest first, optionally filtered."""
    clauses = []
    values: list[Any] = []

    if status in ("open", "resolved"):
        clauses.append("status = ?")
        values.append(status)
    if severity:
        clauses.append("severity = ?")
        values.append(severity.upper())

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    values.append(max(1, min(int(limit), 1000)))

    with _db() as conn:
        rows = conn.execute(
            f"SELECT * FROM incidents {where} ORDER BY detected_at DESC, id DESC LIMIT ?",
            values,
        ).fetchall()

    return [_enrich(_row_to_dict(row)) for row in rows]


def get_stats() -> dict[str, Any]:
    """Aggregate everything the dashboard needs in one API call."""
    now = utc_now_iso()
    with _db() as conn:
        rows = conn.execute(
            "SELECT * FROM incidents ORDER BY detected_at DESC, id DESC LIMIT 2000"
        ).fetchall()

    incidents = [_enrich(_row_to_dict(row), now) for row in rows]

    open_incidents = [i for i in incidents if i["status"] == "open"]
    resolved = [i for i in incidents if i["status"] == "resolved"]

    mttd_values = [i["mttd_seconds"] for i in incidents if i.get("mttd_seconds") is not None]
    mttr_values = [i["duration_seconds"] for i in resolved if i.get("duration_seconds") is not None]

    open_by_severity = {level: 0 for level in ("P1", "P2", "P3", "P4")}
    for incident in open_incidents:
        if incident["severity"] in open_by_severity:
            open_by_severity[incident["severity"]] += 1

    resolved_by_severity = {level: 0 for level in ("P1", "P2", "P3", "P4")}
    for incident in resolved:
        if incident["severity"] in resolved_by_severity:
            resolved_by_severity[incident["severity"]] += 1

    # Incidents per day, grouped by detection date (UTC).
    per_day: dict[str, dict[str, int]] = {}
    for incident in incidents:
        day = str(incident.get("detected_at") or "")[:10]
        if not day:
            continue
        bucket = per_day.setdefault(day, {"date": day, "detected": 0, "open": 0, "resolved": 0})
        bucket["detected"] += 1
        if incident["status"] == "open":
            bucket["open"] += 1
        else:
            bucket["resolved"] += 1

    breached = [i for i in incidents if i["sla_breach"]]

    return {
        "generated_at": now,
        "totals": {
            "all": len(incidents),
            "open": len(open_incidents),
            "resolved": len(resolved),
        },
        "open_by_severity": open_by_severity,
        "resolved_by_severity": resolved_by_severity,
        "mttd_seconds_avg": round(sum(mttd_values) / len(mttd_values)) if mttd_values else None,
        "mttr_seconds_avg": round(sum(mttr_values) / len(mttr_values)) if mttr_values else None,
        "sla_breaches": len(breached),
        "sla_breaches_open": len([i for i in breached if i["status"] == "open"]),
        "per_day": sorted(per_day.values(), key=lambda item: item["date"]),
        "incidents": incidents,
    }
