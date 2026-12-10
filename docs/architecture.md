# Architecture

This document explains how the pieces fit together, what happens to an alert,
and the design decisions behind the demo.

## Components

| Component | Image / code | Port | Role |
|---|---|---|---|
| `node-exporter` | `prom/node-exporter` | 9100 | Exposes host CPU, memory, filesystem, network metrics |
| `prometheus` | `prom/prometheus` | 9090 | Scrapes metrics, evaluates alert rules, forwards alerts |
| `alertmanager` | `prom/alertmanager` | 9093 | Groups/deduplicates alerts, delivers webhooks |
| `uptime-kuma` | `louislam/uptime-kuma` | 3001 | Synthetic uptime checks and notifications |
| `noc-api` | `noc-api/` (FastAPI) | 8000 | Webhooks, SQLite, LLM, Telegram, stats API |
| `dashboard` | `dashboard/` (Streamlit) | 8501 | Read-only UI, auto refresh every 30 s |

All containers share a private Compose network and can reach each other by
service name (`noc-api`, `alertmanager`, etc.).

## Alert flow

```mermaid
sequenceDiagram
    participant NE as node-exporter
    participant PR as Prometheus
    participant AM as Alertmanager
    participant API as noc-api
    participant DB as SQLite
    participant LLM as LLM provider
    participant TG as Telegram
    participant UI as Dashboard

    NE->>PR: metrics every 15 s
    PR->>PR: evaluate rules every 15 s
    PR->>AM: firing alert (after "for" period)
    AM->>API: POST /webhook/alertmanager
    API-->>AM: 202 accepted (work continues in background)
    API->>DB: insert incident (open)
    API->>LLM: structured NOC prompt
    LLM-->>API: root cause + impact + steps + severity
    API->>DB: save AI diagnosis
    API->>TG: HTML alert with diagnosis
    UI->>API: GET /stats every 30 s
    PR->>AM: resolved alert
    AM->>API: POST /webhook/alertmanager (resolved)
    API->>DB: set status=resolved, resolved_at=now
    API->>TG: ✅ recovery message
```

The webhook returns `202 Accepted` **before** the LLM call. This is deliberate:
Alertmanager's webhook timeout is short, and an LLM call can take 10-25 seconds
(plus up to 3 retries and an optional fallback model).
Processing happens in FastAPI background tasks after the response.

## Why deduplicated incidents matter

Alertmanager repeats notifications (`repeat_interval: 4h`) and a grouped webhook
can contain several alerts. Each alert becomes an `AlertEvent` with a stable
`dedupe_key`:

- Alertmanager: `alertmanager:<fingerprint>`
- Uptime Kuma: `uptimekuma:<monitor name>`
- SNS / CloudWatch: `sns:<alarm name>`

While an incident with that key is **open**, new firing notifications update
only the summary and do not create duplicate incidents or resend the LLM. A
resolved notification with the same key closes the open incident.

If a resolved notification arrives with no matching open incident, noc-api
stores it as an already-resolved record so the dashboard still shows the event.

## Severity mapping

`noc-api/app/severity.py` normalises everything to P1-P4:

| Input | Result |
|---|---|
| `P1`, `critical`, `high`, `sev1` | P1 |
| `P2`, `warning`, `medium`, `sev2` | P2 |
| `P3`, `minor`, `low`, `sev3` | P3 |
| `P4`, `info` | P4 |
| No label, alert `InstanceDown`/`DiskFull` | P1 |
| No label, alert `HighCPU`/`HighMemory` | P2 |
| No label, alert `HighLatency` | P3 |

The alert source's severity wins over the alert-name fallback. The LLM is asked
to suggest a severity too, but the demo keeps the source severity so alerts do
not flap because of model output. The suggested severity remains visible in the
diagnosis text.

## SQLite schema

```sql
CREATE TABLE incidents (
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
```

Indexes on `status`, `(dedupe_key, status)` and `detected_at` keep the dashboard
queries fast. WAL mode allows the API and Telegram poller to read/write
concurrently.

## Metrics definitions

Let `detected_at` be when noc-api received the alert and `starts_at` the source's
alert start time.

```
MTTD_seconds   = detected_at - starts_at
MTTR_seconds   = resolved_at - detected_at   (open: now - detected_at)
SLA_limit      = 3600 s for P1, 14400 s for P2, none for P3/P4
SLA_breach     = duration > SLA_limit
avg MTTD/MTTR  = arithmetic mean over incidents that have the value
```

`GET /stats` returns the enriched incidents, averages, totals, open counts by
severity, per-day buckets and SLA breach counts. Streamlit renders this directly
and does no calculations that could drift from the API.

## Failure handling

| Failure | Behaviour |
|---|---|
| LLM key missing / timeout / bad response | Incident is still stored and sent with the “AI unavailable” note. Transient errors (429/500/503) and empty answers are retried 3 times with 2/4/8s backoff, then the optional fallback model is tried. Errors are logged without logging keys. |
| Telegram down / wrong token | Send fails with a warning; the incident is already saved. |
| Duplicate firing alert | No duplicate incident, no duplicate LLM call or Telegram message. |
| Unknown webhook JSON | HTTP 400 for invalid JSON; unknown SNS types are ignored with 200. |
| Dashboard cannot reach API | Shows the error and the startup command instead of crashing. |
| Database path missing | `init_db()` creates parent directories. |

## Security decisions

- No secrets in code or YAML; everything comes from `.env` (ignored by git).
- SNS subscription confirmation is **disabled by default**
  (`SNS_AUTO_CONFIRM=false`) so the demo never modifies AWS resources.
- Webhooks are unauthenticated for simplicity. Production needs a shared
  secret/signature verification, TLS and a reverse proxy.
- The dashboard is read-only and bound to a host port for local use only.

## Deliberate demo limitations

- `node-exporter` in a container on Docker Desktop reports the Linux VM, not
  individual Windows drives.
- `HighLatency` uses Prometheus scrape duration, because no blackbox exporter is
  part of the required stack. Swap the rule for a real probe in production.
- One `noc-api` replica is assumed. Multiple replicas would need a shared DB and
  a single Telegram poller (or Telegram webhooks instead of long polling).
