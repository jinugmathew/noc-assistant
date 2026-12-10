# Demo script (about 15 minutes)

A repeatable walkthrough you can use for a class demo or a recording. Commands
use PowerShell where possible; the simulator runs in Git Bash or WSL.

## Before you start

- Docker Desktop is running with at least 4 GB of memory.
- `.env` contains a Telegram token/chat id and an LLM key (optional but nicer).
- The stack is up:

```powershell
cd D:\noc
docker compose up -d --build
docker compose ps
```

Open these tabs:

1. Dashboard: http://localhost:8501
2. Prometheus alerts: http://localhost:9090/alerts
3. Alertmanager: http://localhost:9093
4. Uptime Kuma: http://localhost:3001
5. Telegram chat with your bot
6. A PowerShell window running `docker compose logs -f noc-api`

## Step 1 - Show the baseline (1 min)

```powershell
Invoke-RestMethod http://localhost:8000/health | ConvertTo-Json
```

Expected: `status: ok`, `database: ok`, `llm_available: true` (if a key is set),
`telegram_configured: true`.

Show the empty dashboard and the three Prometheus targets (all `UP`).

## Step 2 - Trigger HighCPU (3-5 min)

In Git Bash / WSL:

```bash
bash scripts/simulate_incident.sh cpu
```

What happens:

1. A `stress-ng` container uses all CPU cores for 5 minutes.
2. In ~2 minutes `HighCPU` moves from **Pending** to **Firing** in Prometheus.
3. Alertmanager shows the alert and POSTs to `noc-api`.
4. `docker compose logs -f noc-api` shows:
   ```
   Alertmanager webhook: 1 alert(s) accepted
   Inserted incident #1 alertmanager/HighCPU (P2)
   LLM diagnosis received from gemini (nnn chars)
   ```
5. Telegram receives `⚠️ P2 incident — HighCPU` with host, summary and AI
   diagnosis (root cause, impact, runbook steps, severity).
6. The dashboard shows the open incident, MTTD (~2 minutes) and the diagnosis
   viewer. Click the runbook expander.

> No LLM key? The message still arrives with
> “AI unavailable — manual triage required.”

## Step 3 - Resolve HighCPU (1 min)

Either wait for the 5-minute stress to finish, or stop it early:

```bash
docker rm -f noc-cpu-stress
```

`HighCPU` resolves after 2 minutes of normal CPU. Telegram gets `✅ Resolved`,
the dashboard moves the incident to resolved and MTTR is populated.

## Step 4 - Trigger InstanceDown (2-3 min)

```bash
bash scripts/simulate_incident.sh down
```

The script stops `node-exporter` for 120 seconds. After ~1 minute:

- `InstanceDown` fires as **P1**.
- The API stores the incident and sends a P1 Telegram alert.
- The script restarts node-exporter, so the alert resolves and you get a ✅
  message without touching anything else.

This demonstrates the P1 path and a full firing → resolved lifecycle.

## Step 5 - Run all webhook sources (2 min)

```powershell
python tests/test_webhook.py
```

This posts fake Alertmanager, Uptime Kuma and SNS alerts, then verifies:

- health,
- P2 HighCPU firing and resolution with MTTD ≈ 5 minutes,
- Uptime Kuma down/up,
- SNS subscription confirmation is **not** auto-confirmed,
- SNS P1 alarm firing and OK resolution,
- `/stats` aggregates.

If Telegram is configured, expect several test messages. Mention that this is
the same code path used by real monitoring.

## Step 6 - Uptime Kuma live demo (optional, 1 min)

1. Add a monitor for `http://noc-api:8000/health`.
2. Configure the Custom JSON notification with URL
   `http://noc-api:8000/webhook/uptimekuma` and the body from the README.
3. Stop the API briefly (`docker compose stop noc-api`). Uptime Kuma marks it
   down and sends a webhook (the API is down, so it will fail — this is a good
   discussion point: monitoring should not depend on the monitored service).
4. Simpler alternative: use monitor `http://noc-dashboard:8501` and stop only
   the dashboard.

## Step 7 - Show the SLA view

- P1 SLA is 1 hour, P2 is 4 hours.
- For a live breach, create a P1 test alert with a backdated `startsAt`? SLA uses
  detection → resolution, so it needs real time. Instead, explain the formula
  and show that the dashboard flags `⚠️ breached` when a P2 stays open over 4
  hours.
- MTTD/MTTR values from `GET /stats` are the numbers shown in the KPI cards.

## Step 8 - Telegram commands (30 s)

Send these to your bot:

```
/status
/incidents
```

Expected: open counts by severity, average MTTD/MTTR and SLA breaches; then the
last 8 incidents with severity and status.

## Reset between demos

```powershell
bash scripts/simulate_incident.sh cleanup
docker compose down -v
docker compose up -d --build
```

`down -v` deletes only this project's volumes (the SQLite DB and monitoring
data). It does not touch other Docker projects.

## Talking points for the demo

- **Why MTTD uses `startsAt`:** detection time should include the pending period
  of the alert rule, not just webhook receipt.
- **Why background processing:** Alertmanager has a short webhook timeout, LLMs
  are slow.
- **Why deduplication:** alerts repeat; incidents should not.
- **Why fallback messages:** monitoring alerts must never depend on an external
  AI provider being available.
- **Safety boundaries:** no sudo, no cloud calls, SNS auto-confirm disabled,
  simulator caps stress and restores the exporter.
