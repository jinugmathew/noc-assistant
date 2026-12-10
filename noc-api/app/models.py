"""Models shared between webhook parsers and the alert processor."""

from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class AlertEvent:
    """A single normalised alert, regardless of which source produced it."""

    source: str  # alertmanager | uptimekuma | aws-sns
    alert_name: str
    host: str
    severity: str  # P1 - P4
    summary: str
    dedupe_key: str  # stable id used to pair firing and resolved events
    starts_at: Optional[str] = None  # when the alert actually started (for MTTD)
    resolved: bool = False
    raw: dict[str, Any] = field(default_factory=dict)

    def as_public_dict(self) -> dict[str, Any]:
        """Small dict echoed back in the webhook response (no raw payload)."""
        return {
            "source": self.source,
            "alert_name": self.alert_name,
            "host": self.host,
            "severity": self.severity,
            "resolved": self.resolved,
        }
