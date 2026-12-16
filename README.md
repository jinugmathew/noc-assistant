# 🛰️ NOC Assistant

A small, complete **AI-powered Network Operations Center** demo you can run with
Docker Compose on Windows. It monitors real services, detects incidents, asks an
LLM for a diagnosis and runbook steps, sends a Telegram alert, and shows open /
resolved incidents with **MTTD**, **MTTR** and **SLA breaches** on a dashboard.

Built as a student project: simple code, comments everywhere, no hardcoded
secrets, and everything runs locally.

---

## Demo

A deliberate outage (`docker compose stop dashboard`) was detected, diagnosed by the AI and resolved in 1 min 29 s.

| Telegram AI alert | Telegram resolved |
|---|---|
| ![Telegram AI alert](docs/screenshots/telegram-ai-alert.png) | ![Telegram resolved](docs/screenshots/telegram-resolved.png) |

![Dashboard](docs/screenshots/dashboard.png)

![Uptime Kuma monitors](docs/screenshots/uptime-kuma-monitors.png)

## Results

| Metric | Value |
|---|---|
| Automated tests | 9 of 9 passing |
| Demo outage time to resolve | 1 min 29 s |
| Cost to build and run | $0 (local Docker + free tiers) |

---

## What it does

1. **Prometheus** scrapes real host metrics from **node-exporter** and evaluates
   alert rules (`HighCPU`, `HighMemory`, `DiskFull`, `InstanceDown`,
   `HighLatency`).
2. **Alertmanager** sends firing and resolved alerts to the **noc-api** webhook.
3. **Uptime Kuma** can also send down/up notifications to noc-api.
4. **AWS SNS** notifications are supported too (including
   `SubscriptionConfirmation`), but no cloud resources are created by this repo.
5. **noc-api** (FastAPI) saves every incident to **SQLite**, asks an LLM for a
   diagnosis, and sends a **Telegram** message.
6. The **Streamlit dashboard** shows open/resolved incidents, MTTD, MTTR, SLA
   breaches, a per-day chart, and the full AI diagnosis + matching runbook.

---

## Architecture

```mermaid
flowchart LR
  subgraph Monitored["Monitored services"]
    NE["node-exporter :9100"]
    SVC["Your apps / containers"]
  end

  subgraph Observability["Observability"]
    PR["Prometheus :9090"]
    AM["Alertmanager :9093"]
    UK["Uptime Kuma :3001"]
  end

  subgraph Brain["NOC API :8000"]
    WH["Webhook handlers"]
    DB[("SQLite incidents")]
    LLM["LLM layer"]
    TG["Telegram sender"]
    BOT["Command poller"]
  end

  LLMAPI["Gemini / Groq / Ollama"]
  TGA["Telegram chat"]
  DASH["Streamlit dashboard :8501"]

  NE --> PR
  SVC --> PR
  PR -->|alerts| AM
  AM -->|firing + resolved| WH
  UK -->|down + up| WH
  SNS["AWS SNS"] -->|notifications| WH
  WH --> DB
  WH --> LLM
  LLM --> LLMAPI
  WH --> TG
  TG --> TGA
  TGA -->|"/status /incidents"| BOT
  BOT --> DB
  DB -->|REST /stats| DASH
```

More detail: [docs/architecture.md](docs/architecture.md)

---

## Project structure

```text
noc/
├── docker-compose.yml
├── .env.example
├── .gitignore
├── README.md
├── noc-api/
│   ├── Dockerfile
│   ├── requirements.txt
│   └── app/
│       ├── main.py          # FastAPI routes
│       ├── config.py        # env-based settings
│       ├── database.py      # SQLite + MTTD/MTTR/SLA stats
│       ├── webhooks.py      # Alertmanager / Uptime Kuma / SNS parsers
│       ├── processor.py     # dedupe -> LLM -> Telegram pipeline
│       ├── llm.py           # gemini | groq | ollama
│       ├── telegram.py      # alerts + /status + /incidents
│       ├── severity.py      # P1-P4 mapping
│       ├── models.py
│       └── utils.py
├── dashboard/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── app.py
│   └── .streamlit/config.toml
├── prometheus/
│   ├── prometheus.yml
│   └── alert_rules.yml
├── alertmanager/
│   └── alertmanager.yml
├── runbooks/                # 5 markdown runbooks
├── scripts/
│   └── simulate_incident.sh
├── tests/
│   └── test_webhook.py
├── docs/
│   ├── architecture.md
│   ├── demo.md
│   └── troubleshooting.md
└── aws/
    └── README.md            # placeholder for later
```

---

## Quick start (Windows + Docker Desktop)

### Prerequisites

- Docker Desktop for Windows (WSL 2 backend) with at least 4 GB of memory
  available.
- Git Bash or WSL for `scripts/simulate_incident.sh`.
- Python 3.10+ on Windows only if you want to run the test script from the host.

### Run

```powershell
cd D:\noc
Copy-Item .env.example .env
notepad .env                  # optional: add Telegram + LLM keys now, or later
docker compose config         # validate the Compose file
docker compose up -d --build
docker compose ps
```

Open:

| Service | URL |
|---|---|
| Dashboard | http://localhost:8501 |
| API health | http://localhost:8000/health |
| API docs (Swagger) | http://localhost:8000/docs |
| Prometheus | http://localhost:9090 |
| Alertmanager | http://localhost:9093 |
| Uptime Kuma | http://localhost:3001 |

Follow the API log:

```powershell
docker compose logs -f noc-api
```

Stop everything (keeps data):

```powershell
docker compose down
```

Delete the SQLite DB and all demo volumes (fresh start):

```powershell
docker compose down -v
```

> `.env` is ignored by git and excluded from the zip. Only `.env.example` is
> committed.

---

## Configuration

All configuration is environment based. Values are read from `.env` by Docker
Compose.

| Variable | Default | Purpose |
|---|---|---|
| `LLM_PROVIDER` | `gemini` | `gemini`, `groq` or `ollama` |
| `LLM_API_KEY` | empty | API key for Gemini/Groq (not used by Ollama) |
| `LLM_MODEL` | provider default | Override the model name |
| `LLM_FALLBACK_MODEL` | empty | Optional backup model (same provider) |
| `LLM_TIMEOUT_SECONDS` | `25` | Timeout for one LLM request |
| `OLLAMA_BASE_URL` | `http://host.docker.internal:11434` | Local Ollama endpoint |
| `TELEGRAM_BOT_TOKEN` | empty | Bot token from @BotFather |
| `TELEGRAM_CHAT_ID` | empty | Your user/group/channel id |
| `TELEGRAM_POLLING` | `true` | Enable `/status` and `/incidents` replies |
| `SNS_AUTO_CONFIRM` | `false` | Keep false unless you really want auto-confirm |
| `SNS_WEBHOOK_TOKEN` | empty | Shared secret required as `?token=`; empty rejects all SNS calls |
| `SNS_TOPIC_ARN` | empty | Only this exact SNS topic ARN is accepted; empty rejects all |
| `API_PORT` | `8000` | Host port for noc-api |
| `DASHBOARD_PORT` | `8501` | Host port for Streamlit |
| `PROMETHEUS_PORT` | `9090` | Host port for Prometheus |
| `ALERTMANAGER_PORT` | `9093` | Host port for Alertmanager |
| `UPTIME_KUMA_PORT` | `3001` | Host port for Uptime Kuma |
| `NODE_EXPORTER_PORT` | `9100` | Host port for node-exporter |
| `LOG_LEVEL` | `INFO` | API log level |

The LLM layer retries transient provider errors (HTTP 429, 500, 503) and empty
answers up to 3 times with a 2s / 4s / 8s backoff. If `LLM_FALLBACK_MODEL` is
set, it is tried with the same policy after the primary model fails.

If no LLM key is set, the demo still works: incidents are stored and sent to
Telegram with an **“AI unavailable — manual triage required”** note.

---

## Manual setup checklist

These are the one-time steps the code cannot do for you.

### 1. Telegram bot

1. In Telegram, open **@BotFather** → `/newbot` → follow the prompts.
2. Copy the token into `TELEGRAM_BOT_TOKEN`.
3. Send any message to your new bot (a bot cannot message you first).
4. Get your chat id:
   - Open `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` in a browser
     and copy `result[0].message.chat.id`, **or**
   - message **@userinfobot** and copy your numeric id.
5. Put it in `TELEGRAM_CHAT_ID` and restart:
   ```powershell
   docker compose up -d --force-recreate noc-api
   ```
6. In Telegram, send `/status` and `/incidents` to the bot.

> The token is in the URL above, so do not paste that URL into screenshots or
> chats.

### 2. LLM key

Pick one provider:

- **Gemini:** create a key in Google AI Studio, set
  `LLM_PROVIDER=gemini` and `LLM_API_KEY=...`, then set `LLM_MODEL` in `.env`
  (tested with `gemini-4-hydrogen`, fallback `gemini-3.5-flash-lite`).
  Model names change over time, so always use a model currently listed by the provider.
- **Groq:** create a key in the Groq console, set `LLM_PROVIDER=groq` and
  `LLM_API_KEY=...` (default model `llama-3.3-70b-versatile`).
- **Ollama (local, no key):**
  1. Install Ollama on Windows and run `ollama pull llama3.1`.
  2. Start it listening on all interfaces:
     ```powershell
     $env:OLLAMA_HOST="0.0.0.0"; ollama serve
     ```
  3. Set `LLM_PROVIDER=ollama` (model default `llama3.1`).
  4. The container reaches it through `host.docker.internal:11434`.

> Model names change over time. If the provider returns a "model not found"
> error, set `LLM_MODEL` in `.env` to a model currently listed in that
> provider's documentation. The API still stores and sends alerts with the
> "AI unavailable" note if the model call fails.

### 3. Uptime Kuma monitors

1. Open http://localhost:3001 and create the admin account.
2. Add monitors, for example:
   - `NOC API` → HTTP(s) → `http://noc-api:8000/health`
   - `Dashboard` → HTTP(s) → `http://noc-dashboard:8501`
3. **Settings → Notifications → Setup Notification**:
   - Type: **Custom (JSON)** / Webhook
   - URL: `http://noc-api:8000/webhook/uptimekuma`
   - Body:
     ```json
     {
       "monitor": {{ monitorJSON }},
       "heartbeat": {{ heartbeatJSON }}
     }
     ```
   - Enable **Default** so new monitors use it, then click **Test**.
4. Any down/up heartbeat now creates/closes an incident.

> The Test button sends empty monitor data, so a Custom Body test can return 400.
> Use **Preset - application/json** for the webhook, or verify with a real outage.

> Prefer container names (`noc-api`, `noc-dashboard`) over `localhost` when
> Uptime Kuma talks to the API, because it runs inside the Compose network.

### 4. AWS SNS (optional, later)

The endpoint requires `?token=<SNS_WEBHOOK_TOKEN>` on every request and an
exact `TopicArn` match with `SNS_TOPIC_ARN`; otherwise it returns 403. Set both
values in `.env` before connecting SNS. The endpoint handles
`SubscriptionConfirmation` but **does not confirm it by default**. See
[aws/README.md](aws/README.md). Do not expose this local endpoint to the
internet; use a tunnel and signature verification before production.

---

## API

| Method | Path | Description |
|---|---|---|
| `GET` | `/health` | Liveness, DB check, LLM/Telegram config |
| `GET` | `/incidents` | List incidents (`status`, `severity`, `limit`) |
| `GET` | `/incidents/{id}` | Single incident |
| `GET` | `/stats` | Totals, MTTD/MTTR, SLA, per-day chart data, incidents |
| `POST` | `/webhook/alertmanager` | Alertmanager v4 payload (batched, firing/resolved) |
| `POST` | `/webhook/uptimekuma` | Uptime Kuma heartbeat notification |
| `POST` | `/webhook/sns` | AWS SNS notification or subscription confirmation |

Incidents table:

| Column | Meaning |
|---|---|
| `id` | Auto-increment id |
| `source` | `alertmanager`, `uptimekuma`, `aws-sns` |
| `alert_name` | e.g. `HighCPU` |
| `host` | Instance / monitor host |
| `severity` | `P1`-`P4` |
| `status` | `open` or `resolved` |
| `summary` | Human-readable alert text |
| `ai_diagnosis` | LLM output or the “AI unavailable” note |
| `detected_at` | When noc-api stored it (UTC) |
| `resolved_at` | When the resolved webhook arrived (UTC) |
| `starts_at` | When the alert actually started (for MTTD) |
| `dedupe_key` | Pairs firing and resolved notifications |
| `raw_payload` | Original JSON for debugging |

### How MTTD, MTTR and SLA are calculated

- **MTTD** = `detected_at - starts_at`. `starts_at` comes from the alert source
  (e.g. Prometheus `startsAt`). Sources without a start time fall back to the
  receipt time, so MTTD is ~0 for them.
- **MTTR** = `resolved_at - detected_at`.
- **SLA breach** = a P1 incident open/resolved longer than **1 hour**, or a P2
  longer than **4 hours**. P3/P4 have no SLA in this demo.
- Averages are computed by `GET /stats` and shown on the dashboard.

---

## Demo walkthrough

Full script with timings and expected output:
[docs/demo.md](docs/demo.md)

Short version (Git Bash or WSL):

```bash
# 1. Baseline
curl http://localhost:8000/health

# 2. Create a high-CPU incident (~2 minutes to fire)
bash scripts/simulate_incident.sh cpu

# 3. Watch it happen
#    Prometheus  -> http://localhost:9090/alerts
#    Alertmanager-> http://localhost:9093
#    API logs    -> docker compose logs -f noc-api
#    Telegram    -> alert with AI diagnosis
#    Dashboard   -> http://localhost:8501

# 4. Resolve it early (optional; otherwise stress-ng stops after 5 minutes)
docker rm -f noc-cpu-stress

# 5. Create an InstanceDown incident (~1 minute, then auto-recovers)
bash scripts/simulate_incident.sh down

# 6. Run the webhook integration tests (all sources)
python tests/test_webhook.py
```

**DiskFull demo without filling your disk:** temporarily change the threshold
in `prometheus/alert_rules.yml` from `> 85` to `> 1`, reload Prometheus:

```powershell
Invoke-RestMethod -Method Post -Uri http://localhost:9090/-/reload
```

Wait for `DiskFull` to fire, then change the rule back and reload. This is the
safe way to prove the pipeline; the simulator intentionally does not fill the
Docker VM disk.

---

## Testing

The test script uses only the Python standard library and talks to the running
stack:

```powershell
python tests/test_webhook.py
```

It posts fake Alertmanager, Uptime Kuma and SNS alerts, waits for the background
processor, checks severity, AI fallback, MTTD, resolution, and `/stats`. SNS
tests also verify that a wrong/missing token and a wrong topic ARN are rejected
with 403.

> The SNS tests read `SNS_WEBHOOK_TOKEN` and `SNS_TOPIC_ARN` from your shell,
> with test defaults. If you changed them in `.env`, set the same values before
> running the tests.

- Tests create real demo incidents.
- If Telegram is configured, test alerts are sent to your chat.
- Start the stack first: `docker compose up -d --build`.

---

## Screenshots

Real screenshots from a local run are in `docs/screenshots/`.

| Screenshot | What it shows |
|---|---|
| [dashboard.png](docs/screenshots/dashboard.png) | Dashboard KPI row and incident table |
| [telegram-ai-alert.png](docs/screenshots/telegram-ai-alert.png) | Telegram alert with AI diagnosis |
| [telegram-resolved.png](docs/screenshots/telegram-resolved.png) | Telegram resolved notification |
| [uptime-kuma-monitors.png](docs/screenshots/uptime-kuma-monitors.png) | Uptime Kuma monitor list |
| [uptime-kuma-monitor-detail.png](docs/screenshots/uptime-kuma-monitor-detail.png) | Uptime Kuma monitor detail |

![Dashboard](docs/screenshots/dashboard.png)

![Telegram AI alert](docs/screenshots/telegram-ai-alert.png)

![Telegram resolved](docs/screenshots/telegram-resolved.png)

![Uptime Kuma monitors](docs/screenshots/uptime-kuma-monitors.png)

![Uptime Kuma monitor detail](docs/screenshots/uptime-kuma-monitor-detail.png)

---

## Troubleshooting

See [docs/troubleshooting.md](docs/troubleshooting.md). Common ones:

- **No alerts in Prometheus:** wait for `for: 2m`/`5m`; check
  http://localhost:9090/targets.
- **No Telegram messages:** token and chat id must both be set; send the bot a
  message first; check `docker compose logs noc-api` for HTTP errors.
- **Telegram 409 conflict:** more than one process is polling the same bot
  token. Set `TELEGRAM_POLLING=false` for extra replicas.
- **Ollama unreachable:** run `ollama serve` with `OLLAMA_HOST=0.0.0.0`; test
  from the container with `docker compose exec noc-api python -c "..."`.
- **Dashboard says API unreachable:** check `docker compose ps` and
  http://localhost:8000/health.
- **node-exporter disk metrics look odd on Docker Desktop:** the exporter sees
  the Docker Desktop VM, not every Windows drive. On a real Linux host, run
  node-exporter on the host for accurate disk metrics.

---

## Security and limitations (read this)

This is an educational demo, not a hardened production service.

- Alertmanager and Uptime Kuma webhooks are **unauthenticated**. Put them
  behind a reverse proxy with auth/TLS if exposed.
- SNS webhooks require a shared `?token=` secret (constant-time comparison) and
  an exact `TopicArn` match. Configure `SNS_WEBHOOK_TOKEN` and `SNS_TOPIC_ARN`;
  an empty value rejects every SNS request. The token is stripped from logs.
- No AWS SNS **signature verification**; the shared token is not a substitute
  for validating SNS signatures in a real deployment.
- SQLite is not encrypted and lives on a Docker volume.
- Secrets are env vars; use a secret manager in real deployments.
- The dashboard has no login. Bind ports to localhost or add auth.
- `node-exporter` in Docker on Windows reports VM-level metrics. Production
  setups run it directly on each Linux host.
- The `HighLatency` rule uses Prometheus scrape duration as a safe demo proxy,
  not user-facing HTTP latency. Use blackbox-exporter for real latency.
- `SNS_AUTO_CONFIRM=false` is intentional: this project must not create or
  change cloud resources.

---

## Roadmap (AWS stage)

Planned next steps for a small cloud deployment:

- Run the stack on an EC2 `t3.small` with an AWS Budget alert.
- Route a CloudWatch alarm to SNS and into `/webhook/sns`.
- Add a Lambda that reboots a failed instance (with clear guardrails).
- Publish a simple public status page.

## Stage 3: Auto-remediation

CloudWatch alarm `noc-status-check` -> SNS topic `noc-alerts` -> two subscribers:

- **noc-api**: `POST /webhook/sns?token=<SNS_WEBHOOK_TOKEN>` (requires the shared token and exact `SNS_TOPIC_ARN` match) stores the incident and triggers AI diagnosis/Telegram.
- **Lambda auto-reboot** (`aws/lambda_auto_reboot.py`): on `ALARM` waits 20 seconds then reboots the configured instance only; it ignores `OK`. IAM is scoped to `ec2:RebootInstances` on one instance (policy in `aws/README.md`).

> Test note: the end-to-end test used manually published alarm-format SNS messages because CloudShell was unavailable during account verification.

## License / attribution

Student demo project. Use it, change it, and add your own screenshots and
runbooks.
