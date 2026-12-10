# Runbook: Disk Full

**Alert:** `DiskFull` · **Severity:** P1 · **Source:** Prometheus / node-exporter

## What it means

A filesystem is more than **85% full**. At 100% many services fail in confusing
ways: databases stop writing, logs are lost, containers cannot start.

This is a P1 because it can take a service down quickly.

## Quick triage (read-only)

```bash
df -h                                   # filesystem usage
df -i                                   # inode exhaustion also looks "full"
du -xh / --max-depth=2 2>/dev/null | sort -h | tail -20
docker system df                        # images, containers, volumes, build cache
docker logs <container> 2>&1 | tail -50 # is a container writing huge logs?
```

PromQL for the exact series that fired:

```
(1 - node_filesystem_avail_bytes / node_filesystem_size_bytes) * 100
```

## Fix (in order of safety)

1. Rotate or truncate oversized **log files** owned by your services. Prefer the
   application's log rotation; never blanket-delete files you do not own.
2. Remove unused Docker build cache and dangling images:
   ```bash
   docker builder prune -f
   docker image prune -f
   ```
3. Remove old, unused containers or volumes **only after confirming** they are
   not needed:
   ```bash
   docker volume ls
   ```
4. Move data to another disk or expand the volume. On Docker Desktop, the VM
   disk can be compacted from Docker Desktop → Settings → Resources.
5. If the database WAL is huge, check the database's own retention and
   checkpoint settings instead of deleting files.

> Do not run `rm -rf` on system paths. In this project, never delete anything
> outside the project folder.

## Verify

- Filesystem usage drops below 80%.
- The service can write again (test with a small write).
- Alert resolves and Telegram sends ✅.

## Escalate to P1 (already P1) / incident bridge if

- A database or customer-facing service is already read-only or failing.
- You cannot free space without deleting business data.

## Post-incident

Add log rotation, a disk-usage dashboard panel, and a capacity alert at 70% so
you act before 85%.
