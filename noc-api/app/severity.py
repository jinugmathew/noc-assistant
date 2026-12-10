"""Severity normalisation and display helpers.

The project uses four levels:
    P1 - critical, act immediately   (service down, disk full)
    P2 - high, act soon              (high CPU / memory, monitor down)
    P3 - medium, next business hours (latency, warnings)
    P4 - low / informational
"""

from typing import Optional

VALID_SEVERITIES = ("P1", "P2", "P3", "P4")

SEVERITY_EMOJI = {
    "P1": "🚨",
    "P2": "⚠️",
    "P3": "🔔",
    "P4": "ℹ️",
}

# Words that alert sources (Prometheus labels, SNS, manual payloads) may use.
_SEVERITY_ALIASES = {
    "P1": "P1",
    "CRITICAL": "P1",
    "SEV1": "P1",
    "SEV-1": "P1",
    "HIGH": "P1",
    "P2": "P2",
    "WARNING": "P2",
    "SEV2": "P2",
    "SEV-2": "P2",
    "MEDIUM": "P2",
    "P3": "P3",
    "MINOR": "P3",
    "LOW": "P3",
    "SEV3": "P3",
    "SEV-3": "P3",
    "P4": "P4",
    "INFO": "P4",
    "INFORMATIONAL": "P4",
}

# Fallback severities when the alert payload has no usable severity label.
_ALERT_NAME_SEVERITY = {
    "InstanceDown": "P1",
    "DiskFull": "P1",
    "HighCPU": "P2",
    "HighMemory": "P2",
    "HighLatency": "P3",
}


def normalize_severity(value: Optional[str], alert_name: str = "", default: str = "P3") -> str:
    """Convert any severity label into ``P1``-``P4``.

    Order of preference:
      1. the explicit source label (P1, critical, warning, ...),
      2. the alert name (InstanceDown -> P1, HighCPU -> P2, ...),
      3. the supplied default.
    """
    text = str(value or "").strip().upper().replace("_", "-")
    if text in VALID_SEVERITIES:
        return text
    if text in _SEVERITY_ALIASES:
        return _SEVERITY_ALIASES[text]

    if alert_name in _ALERT_NAME_SEVERITY:
        return _ALERT_NAME_SEVERITY[alert_name]

    return default if default in VALID_SEVERITIES else "P3"


def severity_emoji(value: Optional[str]) -> str:
    """Emoji used in Telegram messages and the dashboard."""
    return SEVERITY_EMOJI.get(str(value or "").upper(), "🔔")
