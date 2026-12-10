# Runbook: High Memory

**Alert:** `HighMemory` · **Severity:** P2 · **Source:** Prometheus / node-exporter

## What it means

Less than **15% of memory is available** and the condition has lasted 5
minutes. Without free memory the kernel may start killing processes (OOM).

## Quick triage (read-only)

```bash
free -m                    # Linux host
vmstat 1 5                 # si/so columns show swapping
docker stats --no-stream   # per-container memory usage

# Look for OOM kills (recent lines at the end):
dmesg -T | grep -i -E "oom|killed process" | tail -20
```

Useful PromQL:

```
(1 - (node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)) * 100
```

## Fix

1. If a memory stress container is running, stop it:
   ```bash
   docker rm -f noc-mem-stress
   ```
2. If one service is leaking memory, restart it to recover service first:
   ```bash
   docker compose restart <service>
   ```
3. Check application logs for growing caches, connection leaks or unbounded
   queues. Fix the leak before it fills memory again.
4. If the workload is legitimate, add memory or move a service to another host.
   Do not disable the host's OOM protection to "fix" the alert.

## Verify

- `MemAvailable` recovers above 20%.
- No new OOM kill lines in `dmesg`.
- The alert resolves and Telegram sends the recovery message.

## Escalate to P1 if

- The OOM killer is killing production processes.
- The host is swapping heavily (`si`/`so` consistently above zero).

## Post-incident

Document which process grew, by how much, over what time, and whether a memory
limit is needed to contain it next time.
