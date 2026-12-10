# Runbook: High CPU

**Alert:** `HighCPU` · **Severity:** P2 · **Source:** Prometheus / node-exporter

## What it means

CPU usage on the monitored host has been above **80% for 2 minutes**. Short
spikes are normal; a sustained high value means services will slow down or time
out.

## Quick triage (read-only)

```bash
# What is using the CPU? (containers)
docker stats --no-stream

# Is a simulator or stress container running?
docker ps --filter "name=stress"

# On a Linux host:
top -b -n1 | head -20
mpstat -P ALL 1 3          # per-core breakdown (sysstat package)
uptime                     # load average
```

Check the **Grafana/Prometheus** graph for the same host:

```
100 - (avg by (instance) (rate(node_cpu_seconds_total{mode="idle"}[2m])) * 100)
```

## Fix

1. If `noc-cpu-stress`, `stress-ng` or another test container is running, stop it:
   ```bash
   docker rm -f noc-cpu-stress
   ```
2. If a real service is pegging the CPU, check its logs and restart it:
   ```bash
   docker compose logs --tail=200 <service>
   docker compose restart <service>
   ```
3. If the whole host is overloaded, move a service to another host or add CPU
   limits so one process cannot starve the rest.
4. Do **not** reboot the host until you have captured `top`, logs and the
   Prometheus graph for the post-mortem.

## Verify

- CPU drops below 80% and stays there.
- The `HighCPU` alert resolves in Prometheus (green).
- A ✅ resolved message appears in Telegram.

## Escalate to P1 if

- The host is unresponsive and customer-facing checks are failing.
- CPU stays above 95% for more than 15 minutes despite isolating the process.

## Post-incident

Record the top process, the time window, the root cause and the fix in the
incident notes. Add a capacity or rate-limit ticket if this repeats.
