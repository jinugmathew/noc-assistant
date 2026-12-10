"""Parsers that turn incoming webhook payloads into normalised AlertEvents.

Each source has its own quirky JSON shape, so we keep the parsing here and the
business logic (database + LLM + Telegram) in ``processor.py``.
"""

import json
import logging
from typing import Any, Optional

from .models import AlertEvent
from .severity import normalize_severity
from .utils import normalize_timestamp

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Alertmanager
# ---------------------------------------------------------------------------
def parse_alertmanager(payload: dict[str, Any]) -> list[AlertEvent]:
    """Parse an Alertmanager v4 webhook payload.

    Alertmanager batches alerts: one POST can contain several firing or
    resolved alerts. Example (shortened):
        {"status": "firing",
         "alerts": [{"status": "firing",
                     "labels": {"alertname": "HighCPU", "instance": "node:9100",
                                "severity": "P2"},
                     "annotations": {"summary": "CPU above 80%"},
                     "startsAt": "2026-01-01T10:00:00Z",
                     "fingerprint": "abc123"}]}
    """
    events: list[AlertEvent] = []
    group_status = str(payload.get("status") or "firing").lower()

    for alert in payload.get("alerts") or []:
        if not isinstance(alert, dict):
            continue

        labels = alert.get("labels") or {}
        annotations = alert.get("annotations") or {}

        alert_name = str(labels.get("alertname") or "UnknownAlert")
        host = str(
            labels.get("instance")
            or labels.get("host")
            or labels.get("node")
            or "unknown"
        )
        severity = normalize_severity(labels.get("severity"), alert_name)

        # Per-alert status is more precise than the group status.
        status = str(alert.get("status") or group_status).lower()
        resolved = status == "resolved"

        summary = (
            annotations.get("summary")
            or annotations.get("description")
            or alert_name
        )

        fingerprint = alert.get("fingerprint") or f"{alert_name}-{host}"

        events.append(
            AlertEvent(
                source="alertmanager",
                alert_name=alert_name,
                host=host,
                severity=severity,
                summary=str(summary),
                dedupe_key=f"alertmanager:{fingerprint}",
                starts_at=normalize_timestamp(alert.get("startsAt")),
                resolved=resolved,
                raw=alert,
            )
        )

    return events


# ---------------------------------------------------------------------------
# Uptime Kuma
# ---------------------------------------------------------------------------
def _kuma_is_resolved(status: Any, message: str) -> Optional[bool]:
    """Map Uptime Kuma heartbeat status to resolved True / False / unknown None.

    Official values: 0 = down, 1 = up, 2 = pending, 3 = maintenance.
    Custom webhook templates often send strings ("DOWN"/"UP") instead.
    """
    if isinstance(status, str):
        value = status.strip().lower()
        if value.isdigit():
            status = int(value)
        elif value in ("down", "firing", "alert", "offline"):
            return False
        elif value in ("up", "resolved", "ok", "online", "recovery"):
            return True
        elif value in ("pending", "maintenance"):
            return None

    if status == 0:
        return False
    if status == 1:
        return True
    if status in (2, 3):
        return None

    # No usable status field: fall back to keywords in the message.
    lowered = (message or "").lower()
    if any(word in lowered for word in ("down", "timeout", "connection", "failing", "error")):
        return False
    if any(word in lowered for word in ("up", "recovered", "online", "success")):
        return True
    return None


def parse_uptimekuma(payload: dict[str, Any]) -> list[AlertEvent]:
    """Parse an Uptime Kuma webhook notification.

    Recommended custom body (in the Uptime Kuma notification settings):
        {"monitor": {{ monitorJSON }}, "heartbeat": {{ heartbeatJSON }}}

    We also accept simpler payloads with top-level ``monitor`` / ``status`` /
    ``msg`` keys, which makes manual testing easy.
    """
    monitor_obj = payload.get("monitor")
    monitor = monitor_obj if isinstance(monitor_obj, dict) else {}
    heartbeat_obj = payload.get("heartbeat")
    heartbeat = heartbeat_obj if isinstance(heartbeat_obj, dict) else {}

    name = (
        monitor.get("name")
        or (monitor_obj if isinstance(monitor_obj, str) else None)
        or payload.get("monitor_name")
        or payload.get("name")
        or "uptime-kuma-monitor"
    )
    name = str(name)

    url = str(monitor.get("url") or monitor.get("hostname") or payload.get("url") or "")
    host = url or name

    message = str(
        heartbeat.get("msg")
        or payload.get("msg")
        or payload.get("message")
        or "heartbeat received"
    )

    status = heartbeat.get("status")
    if status is None:
        status = payload.get("status")
    resolved = _kuma_is_resolved(status, message)

    if resolved is None:
        logger.info("Ignoring Uptime Kuma pending/maintenance/unknown heartbeat")
        return []

    severity = normalize_severity(
        payload.get("severity") or heartbeat.get("severity"),
        name,
        default="P2",
    )

    state = "UP" if resolved else "DOWN"
    summary = f"{name} is {state}: {message}"
    detected_at = normalize_timestamp(heartbeat.get("time") or payload.get("time"))

    return [
        AlertEvent(
            source="uptimekuma",
            alert_name=f"UptimeKuma-{name}",
            host=host,
            severity=severity,
            summary=summary,
            dedupe_key=f"uptimekuma:{name}",
            starts_at=detected_at,
            resolved=resolved,
            raw=payload,
        )
    ]


# ---------------------------------------------------------------------------
# AWS SNS (CloudWatch alarms, or plain text notifications)
# ---------------------------------------------------------------------------
def _sns_severity(alarm_name: str, data: dict[str, Any]) -> str:
    """Pick a severity from explicit fields or keywords in the alarm name."""
    explicit = data.get("Severity") or data.get("severity")
    if explicit:
        return normalize_severity(str(explicit), alarm_name, default="P2")

    upper = alarm_name.upper()
    if "CRITICAL" in upper or "P1" in upper or "DOWN" in upper:
        return "P1"
    if "WARNING" in upper or "P2" in upper:
        return "P2"
    return "P2"


def parse_sns(payload: dict[str, Any]) -> list[AlertEvent]:
    """Parse an SNS ``Notification`` envelope.

    The interesting alarm data is JSON encoded inside the ``Message`` field.
    A plain text ``Message`` is also handled gracefully.
    """
    subject = str(payload.get("Subject") or "")
    message = payload.get("Message", "")

    data: dict[str, Any] = {}
    if isinstance(message, dict):
        data = message
    elif isinstance(message, str) and message.strip().startswith("{"):
        try:
            parsed = json.loads(message)
            if isinstance(parsed, dict):
                data = parsed
        except json.JSONDecodeError:
            logger.warning("SNS Message looked like JSON but could not be parsed")

    alarm_name = str(
        data.get("AlarmName")
        or subject
        or data.get("eventType")
        or "AWS-SNS-Alert"
    )

    new_state = str(data.get("NewStateValue") or data.get("state") or "ALARM").upper()
    resolved = new_state == "OK"

    reason = str(
        data.get("NewStateReason")
        or data.get("reason")
        or (message if isinstance(message, str) else "")
        or "SNS notification received"
    )

    # Host can come from CloudWatch dimensions.
    host = "-"
    trigger = data.get("Trigger") if isinstance(data.get("Trigger"), dict) else {}
    dimensions = trigger.get("Dimensions") or data.get("Dimensions") or []
    if isinstance(dimensions, list):
        for dimension in dimensions:
            if not isinstance(dimension, dict):
                continue
            if str(dimension.get("name", "")).lower() in (
                "instanceid",
                "instance",
                "host",
                "autoscalinggroupname",
            ):
                host = str(dimension.get("value") or "-")
                break

    severity = "P1" if new_state == "ALARM" else _sns_severity(alarm_name, data)
    summary = f"{alarm_name}: {reason}"[:1500]

    return [
        AlertEvent(
            source="aws-sns",
            alert_name=alarm_name,
            host=host,
            severity=severity,
            summary=summary,
            dedupe_key=f"sns:{alarm_name}",
            starts_at=normalize_timestamp(
                data.get("StateChangeTime") or payload.get("Timestamp")
            ),
            resolved=resolved,
            raw={"sns": {k: v for k, v in payload.items() if k != "Message"}, "alarm": data},
        )
    ]
