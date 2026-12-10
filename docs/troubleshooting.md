# Troubleshooting

## Docker / Compose

### `docker compose config` fails

- Make sure you are in `D:\noc` (where `docker-compose.yml` lives).
- If an env variable looks wrong, check `.env` (copy from `.env.example`).
- Docker Compose v2 is required. Check with `docker compose version`.

### Ports already in use

Change the host ports in `.env`, for example:

```env
API_PORT=8001
DASHBOARD_PORT=8502
```

and run `docker compose up -d` again.

### Containers keep restarting

```powershell
docker compose ps
docker compose logs --tail=200 noc-api
docker compose logs --tail=100 prometheus
```

Most common causes: a typo in `.env`, a bad YAML edit, or a missing config file.

### Full reset

```powershell
docker compose down -v
docker compose up -d --build
```

This removes only this project's volumes.

## Prometheus / alerts

### Targets are DOWN

Open http://localhost:9090/targets. If `node-exporter` is down, check:

```powershell
docker compose ps node-exporter
docker compose logs node-exporter
```

The `InstanceDown` alert is expected to fire when you deliberately stop it.

### Alert never fires

- The rule uses a `for:` duration (2m / 5m). Wait long enough.
- Prometheus evaluates every 15 s; check the Graph tab with the rule's PromQL.
- `DiskFull` may have no matching filesystem on Docker Desktop (the container's
  filesystem filters exclude `overlay`). This is a known Docker-on-Windows
  limitation; lower the threshold or mount a real path to demo it.

### No webhook reaches noc-api

Check the Alertmanager UI (http://localhost:9093) for delivery errors, then:

```powershell
docker compose exec alertmanager wget -qO- http://noc-api:8000/health
```

(If `wget` is unavailable, use `docker compose exec noc-api python -c "..."`.)

## LLM

### “AI unavailable” in Telegram

Expected when no key is configured. Otherwise:

```powershell
docker compose logs noc-api | Select-String -Pattern "LLM"
```

- **Gemini/Groq:** key present? model name correct? out of quota?
- **Ollama:** is it running on Windows?

```powershell
ollama list
$env:OLLAMA_HOST="0.0.0.0"; ollama serve
```

From inside the container:

```powershell
docker compose exec noc-api python -c "import urllib.request; print(urllib.request.urlopen('http://host.docker.internal:11434/api/tags', timeout=5).status)"
```

Also pull the model: `ollama pull llama3.1`.

### LLM is slow

The default timeout is 25 s. Increase `LLM_TIMEOUT_SECONDS` in `.env`, or use a
faster model. The alert is stored immediately; only the diagnosis waits.

## Telegram

### No messages

1. Token and chat id both set in `.env`.
2. Send your bot a message first (bots cannot start a conversation).
3. Restart the API: `docker compose up -d --force-recreate noc-api`.
4. Check logs for `Telegram sendMessage failed: HTTP 400 ...` (usually wrong
   chat id) or `401` (wrong token).

### `/status` and `/incidents` do nothing

- `TELEGRAM_POLLING=true` and the bot configured.
- Only one process may poll a bot at a time. If you run extra API replicas or a
  local copy, you will see HTTP 409 conflicts in the log. Set
  `TELEGRAM_POLLING=false` for all but one.
- If you previously set a webhook on the bot, remove it:
  `https://api.telegram.org/bot<TOKEN>/deleteWebhook`.

## Dashboard

### “Cannot reach the NOC API”

```powershell
docker compose ps
Invoke-RestMethod http://localhost:8000/health
```

The dashboard uses `API_BASE_URL=http://noc-api:8000` inside Docker. For local
development outside Docker, set `API_BASE_URL=http://localhost:8000` before
`streamlit run dashboard/app.py`.

### Dashboard is empty

No incidents yet. Run:

```bash
bash scripts/simulate_incident.sh cpu
```

or `python tests/test_webhook.py`.

### Streamlit autorefresh not working

Check the container logs and that `streamlit-autorefresh` installed:

```powershell
docker compose logs dashboard
```

The toggle in the sidebar disables auto-refresh; the manual refresh button always
works.

## SQLite

Inspect the database from the container:

```powershell
docker compose exec noc-api python -c "import sqlite3; c=sqlite3.connect('/data/noc.db'); print(c.execute('select id,severity,status,alert_name from incidents order by id desc limit 10').fetchall())"
```

If the DB seems locked, check for many parallel writers; the project uses WAL and
a 5 s busy timeout.

## Tests

### `python tests/test_webhook.py` fails to connect

Start the stack first. If you changed `API_PORT`, set:

```powershell
$env:NOC_API_URL="http://localhost:8001"
python tests/test_webhook.py
```

### Tests time out waiting for an incident

- Check `docker compose logs -f noc-api` for errors.
- An LLM call may be slow (up to `LLM_TIMEOUT_SECONDS`); the tests wait 60 s per
  incident.
- Verify `GET /incidents?limit=5` returns the test host.

## Docker Desktop disk pressure

Docker Desktop stores images and volumes in a VM. If builds fail with “no space
left on device”, use Docker Desktop → Settings → Resources to increase the disk,
or prune unused data:

```powershell
docker system df
docker image prune -f
docker builder prune -f
```

Only prune when you understand what will be removed; never delete random files
outside this project.
