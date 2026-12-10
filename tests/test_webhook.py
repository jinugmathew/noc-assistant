"""End-to-end webhook tests for the NOC Assistant.

These tests run against the API inside Docker Compose. They POST fake alerts,
wait for the background processor to store them, then verify the incident and
resolution flow.

Usage (Windows PowerShell or Git Bash):
    python tests/test_webhook.py

Optional:
    set NOC_API_URL=http://localhost:8000     # PowerShell
    export NOC_API_URL=http://localhost:8000  # Git Bash

The SNS tests read SNS_WEBHOOK_TOKEN and SNS_TOPIC_ARN from the environment,
with safe test defaults. If you changed them in .env, set the same values in
your shell before running the tests.

The tests create real incidents (and real Telegram messages if the bot is
configured). They use a timestamp suffix so repeated runs do not collide.
"""

import json
import os
import sys
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

BASE_URL = os.getenv("NOC_API_URL", "http://localhost:8000").rstrip("/")
SUFFIX = str(int(time.time()))
WAIT_TIMEOUT = 90  # seconds; allows time for a slow LLM call

# Must match the values used by the running noc-api container.
SNS_TOKEN = os.getenv("SNS_WEBHOOK_TOKEN", "test-sns-token")
SNS_TOPIC_ARN = os.getenv(
    "SNS_TOPIC_ARN", "arn:aws:sns:us-east-1:123456789012:noc-demo"
)


def http_json(method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    """Perform a JSON HTTP request using only the standard library.

    HTTP error statuses are returned instead of raised so tests can assert on
    403/400 responses.
    """
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        BASE_URL + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            body = response.read().decode("utf-8") or "{}"
            return response.status, json.loads(body)
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read().decode("utf-8") or "{}"
        finally:
            exc.close()
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError:
            parsed = {"detail": body}
        return exc.code, parsed


def sns_path(token: str | None = SNS_TOKEN) -> str:
    """Build the SNS webhook path with the shared token query parameter."""
    if token is None:
        return "/webhook/sns"
    return "/webhook/sns?" + urlencode({"token": token})


def wait_for_incident(match, timeout: int = WAIT_TIMEOUT) -> dict:
    """Poll /incidents until an incident matches the predicate."""
    deadline = time.time() + timeout
    last_seen: list[dict] = []
    while time.time() < deadline:
        _, body = http_json("GET", "/incidents?limit=200")
        last_seen = body.get("incidents", [])
        for incident in last_seen:
            if match(incident):
                return incident
        time.sleep(2)
    raise AssertionError(
        f"Timed out after {timeout}s waiting for an incident. "
        f"Last {len(last_seen)} incidents: "
        + ", ".join(f"#{i['id']} {i['alert_name']}" for i in last_seen[:5])
    )


def wait_for_diagnosis(incident_id: int, timeout: int = 30) -> dict:
    """Poll one incident every second until its AI diagnosis is stored.

    The webhook is acknowledged immediately and diagnosis happens in a
    background task, so the incident can exist while ``ai_diagnosis`` is still
    empty. Polling avoids a flaky test that depends on LLM/Telegram latency.
    """
    deadline = time.time() + timeout
    last_body: dict = {}
    while time.time() < deadline:
        _, last_body = http_json("GET", f"/incidents/{incident_id}")
        if str(last_body.get("ai_diagnosis") or "").strip():
            return last_body
        time.sleep(1)

    raise AssertionError(
        f"AI diagnosis was not stored within {timeout}s for incident #{incident_id}. "
        f"Last ai_diagnosis value: {last_body.get('ai_diagnosis')!r}"
    )


def iso_minutes_ago(minutes: int) -> str:
    """ISO timestamp a few minutes in the past (for a realistic MTTD)."""
    return (
        datetime.now(timezone.utc) - timedelta(minutes=minutes)
    ).isoformat(timespec="seconds")


class NocWebhookTests(unittest.TestCase):
    """All tests share one running stack; each uses unique names."""

    def test_01_health(self) -> None:
        status, body = http_json("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["database"], "ok")
        print(
            f"\n[health] llm_available={body['llm_available']} "
            f"telegram_configured={body['telegram_configured']}"
        )

    def test_02_alertmanager_firing_and_resolved(self) -> None:
        fingerprint = f"test-am-{SUFFIX}"
        host = f"test-host-{SUFFIX}:9100"
        started = iso_minutes_ago(5)

        firing = {
            "version": "4",
            "status": "firing",
            "groupKey": f"test-group-{SUFFIX}",
            "alerts": [
                {
                    "status": "firing",
                    "labels": {
                        "alertname": "HighCPU",
                        "instance": host,
                        "severity": "P2",
                        "job": "node-exporter",
                    },
                    "annotations": {
                        "summary": "High CPU usage on test host",
                        "description": "CPU above 80% for 2 minutes (test alert).",
                    },
                    "startsAt": started,
                    "endsAt": "0001-01-01T00:00:00Z",
                    "fingerprint": fingerprint,
                }
            ],
        }

        status, body = http_json("POST", "/webhook/alertmanager", firing)
        self.assertEqual(status, 202, body)
        self.assertEqual(body["count"], 1)

        incident = wait_for_incident(
            lambda item: item["host"] == host and item["status"] == "open"
        )
        # Diagnosis is written by a background task after LLM completion.
        incident = wait_for_diagnosis(incident["id"])
        self.assertEqual(incident["severity"], "P2")
        self.assertEqual(incident["source"], "alertmanager")
        self.assertTrue(
            incident["ai_diagnosis"].strip(),
            "AI diagnosis or fallback note should be stored",
        )
        self.assertIsNotNone(incident["mttd_seconds"])
        self.assertGreaterEqual(incident["mttd_seconds"], 240)
        print(
            f"\n[alertmanager] incident #{incident['id']} open, "
            f"MTTD={incident['mttd_seconds']}s, "
            f"diagnosis={'AI' if 'AI unavailable' not in incident['ai_diagnosis'] else 'fallback'}"
        )

        resolved = {
            "version": "4",
            "status": "resolved",
            "groupKey": f"test-group-{SUFFIX}",
            "alerts": [
                {
                    "status": "resolved",
                    "labels": {
                        "alertname": "HighCPU",
                        "instance": host,
                        "severity": "P2",
                        "job": "node-exporter",
                    },
                    "annotations": {"summary": "High CPU usage on test host"},
                    "startsAt": started,
                    "endsAt": iso_minutes_ago(0),
                    "fingerprint": fingerprint,
                }
            ],
        }

        status, body = http_json("POST", "/webhook/alertmanager", resolved)
        self.assertEqual(status, 202, body)

        closed = wait_for_incident(
            lambda item: item["id"] == incident["id"] and item["status"] == "resolved"
        )
        self.assertIsNotNone(closed["resolved_at"])
        self.assertIsNotNone(closed["duration_seconds"])
        print(f"[alertmanager] incident #{closed['id']} resolved after {closed['duration_human']}")

    def test_03_uptimekuma_down_and_up(self) -> None:
        name = f"Demo monitor {SUFFIX}"
        down_payload = {
            "monitor": {"name": name, "url": "https://example.com/health"},
            "heartbeat": {
                "status": 0,
                "msg": "connect ECONNREFUSED",
                "time": iso_minutes_ago(0),
            },
        }

        status, body = http_json("POST", "/webhook/uptimekuma", down_payload)
        self.assertEqual(status, 202, body)
        self.assertEqual(body["count"], 1)

        incident = wait_for_incident(
            lambda item: item["alert_name"] == f"UptimeKuma-{name}"
            and item["status"] == "open"
        )
        # Wait for the background diagnosis task before asserting on the text.
        incident = wait_for_diagnosis(incident["id"])
        self.assertEqual(incident["severity"], "P2")
        self.assertTrue(
            incident["ai_diagnosis"].strip(),
            "AI diagnosis or fallback note should be stored",
        )
        print(f"\n[uptimekuma] incident #{incident['id']} open for '{name}'")

        up_payload = {
            "monitor": {"name": name, "url": "https://example.com/health"},
            "heartbeat": {"status": 1, "msg": "200 - OK", "time": iso_minutes_ago(0)},
        }
        status, body = http_json("POST", "/webhook/uptimekuma", up_payload)
        self.assertEqual(status, 202, body)

        closed = wait_for_incident(
            lambda item: item["id"] == incident["id"] and item["status"] == "resolved"
        )
        self.assertIsNotNone(closed["resolved_at"])
        print(f"[uptimekuma] incident #{closed['id']} resolved")

    def test_04_sns_subscription_is_not_auto_confirmed(self) -> None:
        payload = {
            "Type": "SubscriptionConfirmation",
            "MessageId": f"msg-{SUFFIX}",
            "TopicArn": SNS_TOPIC_ARN,
            "Message": "You have chosen to subscribe to the topic.",
            "SubscribeURL": "https://sns.us-east-1.amazonaws.com/?Action=ConfirmSubscription",
        }
        status, body = http_json("POST", sns_path(), payload)
        self.assertEqual(status, 202, body)
        self.assertEqual(body["status"], "confirmation_pending")

    def test_04b_sns_rejects_wrong_token(self) -> None:
        payload = {
            "Type": "Notification",
            "MessageId": f"msg-wrong-token-{SUFFIX}",
            "TopicArn": SNS_TOPIC_ARN,
            "Message": "{}",
        }
        status, body = http_json("POST", sns_path("definitely-wrong"), payload)
        self.assertEqual(status, 403, body)

    def test_04c_sns_rejects_missing_token(self) -> None:
        payload = {
            "Type": "Notification",
            "MessageId": f"msg-no-token-{SUFFIX}",
            "TopicArn": SNS_TOPIC_ARN,
            "Message": "{}",
        }
        status, body = http_json("POST", sns_path(None), payload)
        self.assertEqual(status, 403, body)

    def test_04d_sns_rejects_wrong_topic(self) -> None:
        payload = {
            "Type": "Notification",
            "MessageId": f"msg-wrong-topic-{SUFFIX}",
            "TopicArn": "arn:aws:sns:us-east-1:123456789012:wrong-topic",
            "Message": "{}",
        }
        status, body = http_json("POST", sns_path(), payload)
        self.assertEqual(status, 403, body)

    def test_05_sns_alarm_firing_and_ok(self) -> None:
        alarm_name = f"TestAlarm-Critical-{SUFFIX}"

        def sns_payload(state: str) -> dict:
            message = {
                "AlarmName": alarm_name,
                "AlarmDescription": "Test CloudWatch alarm",
                "NewStateValue": state,
                "NewStateReason": "CPUUtilization above 90 for 5 minutes",
                "StateChangeTime": iso_minutes_ago(3),
                "Trigger": {
                    "MetricName": "CPUUtilization",
                    "Dimensions": [
                        {"name": "InstanceId", "value": f"i-{SUFFIX}"}
                    ],
                },
            }
            return {
                "Type": "Notification",
                "MessageId": f"msg-{state}-{SUFFIX}",
                "TopicArn": SNS_TOPIC_ARN,
                "Subject": alarm_name,
                "Message": json.dumps(message),
                "Timestamp": iso_minutes_ago(0),
            }

        status, body = http_json("POST", sns_path(), sns_payload("ALARM"))
        self.assertEqual(status, 202, body)
        self.assertEqual(body["count"], 1)

        incident = wait_for_incident(
            lambda item: item["alert_name"] == alarm_name and item["status"] == "open"
        )
        self.assertEqual(incident["severity"], "P1")
        self.assertEqual(incident["host"], f"i-{SUFFIX}")
        print(f"\n[sns] incident #{incident['id']} open as P1")

        status, body = http_json("POST", sns_path(), sns_payload("OK"))
        self.assertEqual(status, 202, body)

        closed = wait_for_incident(
            lambda item: item["id"] == incident["id"] and item["status"] == "resolved"
        )
        self.assertIsNotNone(closed["resolved_at"])
        print(f"[sns] incident #{closed['id']} resolved")

    def test_06_stats(self) -> None:
        status, body = http_json("GET", "/stats")
        self.assertEqual(status, 200)
        self.assertIn("mttd_seconds_avg", body)
        self.assertIn("mttr_seconds_avg", body)
        self.assertIn("per_day", body)
        self.assertIsInstance(body["incidents"], list)
        print(
            f"\n[stats] incidents={body['totals']['all']} "
            f"open={body['totals']['open']} resolved={body['totals']['resolved']} "
            f"sla_breaches={body['sla_breaches']}"
        )


if __name__ == "__main__":
    print(f"Testing NOC API at {BASE_URL}")
    try:
        http_json("GET", "/health")
    except (urllib.error.URLError, ConnectionError) as exc:
        print(f"\nERROR: cannot reach {BASE_URL}/health - {exc}")
        print("Start the stack first: docker compose up -d --build")
        sys.exit(2)

    unittest.main(verbosity=2)
