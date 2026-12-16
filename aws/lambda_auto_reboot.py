"""Lambda subscriber for SNS alarm notifications.

Purpose: auto-remediate a single stuck EC2 instance by rebooting it when a
CloudWatch alarm enters ALARM state. It ignores OK/INSUFFICIENT_DATA.

Safety guardrails:
- Only acts on NewStateValue == "ALARM".
- Reboots only the configured INSTANCE_ID (no discovery, no wildcards).
- IAM should allow ec2:RebootInstances on that one instance only.
- Waits 20 seconds before rebooting to give in-flight logs a chance to flush.

Environment variables:
- INSTANCE_ID: the EC2 instance to reboot (required).
- WAIT_SECONDS: delay before reboot (default: 20).
"""

from __future__ import annotations

import json
import os
import time

import boto3

INSTANCE_ID = os.environ.get("INSTANCE_ID", "").strip()
WAIT_SECONDS = int(os.environ.get("WAIT_SECONDS", "20"))


def _extract_alarm(record: dict) -> dict:
    """Return the CloudWatch alarm payload from an SNS record."""
    sns = record.get("Sns", {})
    message = sns.get("Message", "{}")
    if isinstance(message, str):
        try:
            return json.loads(message)
        except json.JSONDecodeError:
            return {"raw_message": message}
    return message if isinstance(message, dict) else {}


def lambda_handler(event, context):
    """Handle SNS-wrapped CloudWatch alarm notifications."""
    if not INSTANCE_ID:
        raise ValueError("INSTANCE_ID environment variable is required")

    ec2 = boto3.client("ec2")
    results = []

    for record in event.get("Records", []):
        alarm = _extract_alarm(record)
        alarm_name = alarm.get("AlarmName", "unknown")
        state = str(alarm.get("NewStateValue", "")).upper()

        if state != "ALARM":
            # OK / INSUFFICIENT_DATA: no action.
            results.append({"alarm": alarm_name, "state": state, "action": "ignored"})
            continue

        # Brief delay so logs/metrics can flush before reboot.
        time.sleep(max(WAIT_SECONDS, 0))
        ec2.reboot_instances(InstanceIds=[INSTANCE_ID])
        results.append(
            {
                "alarm": alarm_name,
                "state": state,
                "action": "reboot_requested",
                "instance_id": INSTANCE_ID,
                "wait_seconds": WAIT_SECONDS,
            }
        )

    return {"ok": True, "results": results}
