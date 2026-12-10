# Runbook: High Latency

**Alert:** `HighLatency` · **Severity:** P3 · **Source:** Prometheus

## What it means

In this demo, `HighLatency` fires when the **average Prometheus scrape duration
is above 1 second for 5 minutes**. It is a proxy for a slow host or slow
exporter.

For real user-facing latency, add a `blackbox-exporter` probe and alert on:

```
histogram_quantile(0.95, sum by (le) (rate(probe_duration_seconds_bucket[5m]))) > 0.5
```

## Quick triage (read-only)

```bash
# Is the host itself slow?
uptime
top -b -n1 | head -20
docker stats --no-stream

# Check scrape duration per target in Prometheus:
# http://localhost:9090/graph?g0.expr=scrape_duration_seconds
```

Look at <http://localhost:9090/targets> for the slow job and its last error. Then
check the path between Prometheus and the target:

```bash
ping -c 4 <target-host>
traceroute <target-host>
```

Also compare with CPU and memory dashboards: latency is often a symptom of
resource pressure, not a network problem.

## Fix

1. Reduce load on the target (stop a stress container, restart a runaway
   service).
2. If DNS is slow, fix the resolver or add caching.
3. If the network path is congested or lossy, involve the network team.
4. If only the exporter is slow (large `/proc` or many filesystems), tune
   node-exporter collectors or give the container more CPU.
5. For HTTP latency, add blackbox-exporter probes with a proper timeout and
   alert on the 95th percentile.

## Verify

- `scrape_duration_seconds` is back under 1 second.
- User-facing checks (Uptime Kuma) are green and fast.
- The alert resolves and Telegram sends ✅.

## Escalate to P1 if

- Latency is causing failed requests or timeouts for customers.
- A dependent service starts timing out, creating a cascade.

## Post-incident

Record the latency percentile before/after, the bottleneck and the capacity or
code change that prevents a repeat.
