"""Small date/time helpers shared by the API, database and Telegram bot."""

from datetime import datetime, timezone
from typing import Optional


def utc_now_iso() -> str:
    """Current time as an ISO-8601 string in UTC (seconds precision)."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_timestamp(value: Optional[str]) -> Optional[datetime]:
    """Parse an ISO timestamp (including the trailing ``Z`` form).

    Returns ``None`` for empty or malformed values instead of raising, so a bad
    alert payload can never crash the webhook.
    """
    if not value or not isinstance(value, str):
        return None
    try:
        # Python's fromisoformat does not understand a trailing "Z" before 3.11.
        cleaned = value.strip().replace("Z", "+00:00")
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def normalize_timestamp(value: Optional[str]) -> Optional[str]:
    """Return a clean UTC ISO string, or ``None`` if parsing failed."""
    parsed = parse_timestamp(value)
    if parsed is None:
        return None
    return parsed.isoformat(timespec="seconds")


def seconds_between(start: Optional[str], end: Optional[str]) -> Optional[int]:
    """Whole seconds from ``start`` to ``end``, clamped at zero.

    ``None`` is returned when either timestamp is missing. Clamping avoids
    negative numbers caused by clock skew between containers.
    """
    start_dt = parse_timestamp(start)
    end_dt = parse_timestamp(end)
    if start_dt is None or end_dt is None:
        return None
    return max(0, int((end_dt - start_dt).total_seconds()))


def human_duration(seconds: Optional[float]) -> str:
    """Turn seconds into a short human readable string (e.g. ``1h 5m``)."""
    if seconds is None:
        return "—"
    total = max(0, int(seconds))
    if total < 60:
        return f"{total}s"
    minutes, sec = divmod(total, 60)
    if minutes < 60:
        return f"{minutes}m {sec}s" if sec else f"{minutes}m"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    days, hours = divmod(hours, 24)
    return f"{days}d {hours}h" if hours else f"{days}d"
