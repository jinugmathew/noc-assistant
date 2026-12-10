# Runbook: Instance Down

**Alert:** `InstanceDown` · **Severity:** P1 · **Source:** Prometheus / node-exporter

## What it means

Prometheus has failed to scrape a target for **1 minute** (`up == 0`). The
target is either stopped, crashed, unreachable, or its exporter is broken.

In the demo, `scripts/simulate_incident.sh down` stops `node-exporter` and this
alert fires about a minute later.

## Quick triage (read-only)

```bash
docker compose ps                       # is the container running?
docker compose logs --tail=100 node-exporter
docker inspect --format '{{.State.Status}} exit={{.State.ExitCode}}' noc-node-exporter

# From another container on the same network:
docker compose exec noc-api python -c "import urllib.request; print(urllib.request.urlopen('http://node-exporter:9100/metrics', timeout=3).status)"
```

Check the Prometheus target page: <http://localhost:9090/targets> — it shows the
last scrape error.

## Fix

1. If the target was stopped on purpose (maintenance), start it again:
   ```bash
   docker compose start node-exporter
   ```
2. If it crashed, fix the cause first (config, port conflict, disk full), then:
   ```bash
   docker compose restart node-exporter
   ```
3. If the whole host is down, use your out-of-band access (console, cloud
   provider, physical access). Do not assume the monitoring host is healthy.
4. If the network path is broken, check DNS, firewall rules and routing between
   Prometheus and the target.

## Verify

- `up{job="node-exporter"}` returns `1` in Prometheus.
- Target page shows UP.
- The incident closes in the dashboard and a ✅ message arrives in Telegram.

## Escalate if

- The host is unreachable by every path.
- Multiple targets are down at once (possible network or platform incident).

## Post-incident

Decide whether the service needs a restart policy, a redundant replica, or a
better health check. A single-instance dependency is a single point of failure.
