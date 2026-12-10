#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# NOC Assistant - incident simulator
#
# Usage (from the project folder):
#   ./scripts/simulate_incident.sh cpu      # 5 min CPU load -> HighCPU alert
#   ./scripts/simulate_incident.sh memory   # 5 min memory load -> HighMemory alert
#   ./scripts/simulate_incident.sh down     # stop node-exporter -> InstanceDown
#   ./scripts/simulate_incident.sh status   # show stack status
#   ./scripts/simulate_incident.sh cleanup  # remove stress containers, restart exporter
#
# On Windows, run this from Git Bash or WSL (Docker Desktop must be running).
# No sudo is needed and nothing outside this project is touched.
# ---------------------------------------------------------------------------
set -euo pipefail

cd "$(dirname "$0")/.."

STRESS_IMAGE="${STRESS_IMAGE:-alexeiled/stress-ng:latest}"
CPU_CONTAINER="noc-cpu-stress"
MEM_CONTAINER="noc-mem-stress"

usage() {
  cat <<'EOF'
Usage: ./scripts/simulate_incident.sh <command>

Commands:
  cpu       Run 5 minutes of CPU stress (all cores, 90% load)
  memory    Run 5 minutes of memory stress (about 60% of available RAM)
  down      Stop node-exporter for 2 minutes, then start it again
  status    Show the docker compose services
  cleanup   Remove stress containers and make sure node-exporter is running

Notes:
  - HighCPU fires after ~2 minutes of high CPU; HighMemory after ~5 minutes.
  - InstanceDown fires after ~1 minute without a successful scrape.
  - DiskFull is not simulated here on purpose: filling the Docker VM disk is
    risky. Demo it by temporarily lowering the threshold in
    prometheus/alert_rules.yml (for example > 1%), then reloading Prometheus.
EOF
}

require_docker() {
  if ! command -v docker >/dev/null 2>&1; then
    echo "ERROR: docker was not found in PATH. Start Docker Desktop first." >&2
    exit 1
  fi
}

case "${1:-}" in
  cpu)
    require_docker
    echo "Starting 5 minutes of CPU stress in container '${CPU_CONTAINER}'..."
    docker rm -f "${CPU_CONTAINER}" >/dev/null 2>&1 || true
    docker run -d --rm --name "${CPU_CONTAINER}" "${STRESS_IMAGE}" \
      --cpu 0 --cpu-load 90 --timeout 300s --metrics-brief
    echo "Watch HighCPU:  http://localhost:9090/alerts"
    echo "Follow API log: docker compose logs -f noc-api"
    ;;

  memory)
    require_docker
    echo "Starting 5 minutes of memory stress in container '${MEM_CONTAINER}'..."
    docker rm -f "${MEM_CONTAINER}" >/dev/null 2>&1 || true
    docker run -d --rm --name "${MEM_CONTAINER}" "${STRESS_IMAGE}" \
      --vm 1 --vm-bytes 60% --vm-keep --timeout 300s
    echo "Memory stress is intentionally capped at 60% of available RAM."
    echo "Watch HighMemory: http://localhost:9090/alerts"
    ;;

  down)
    require_docker
    echo "Stopping node-exporter to trigger InstanceDown..."
    # Always bring it back, even if the script is interrupted.
    trap 'docker compose start node-exporter >/dev/null 2>&1 || true' INT TERM
    docker compose stop node-exporter
    echo "Waiting 120 seconds (alert fires after ~60 seconds)..."
    sleep 120
    docker compose start node-exporter
    trap - INT TERM
    echo "node-exporter started again. The alert should resolve within a minute."
    ;;

  status)
    require_docker
    docker compose ps
    ;;

  cleanup)
    require_docker
    docker rm -f "${CPU_CONTAINER}" "${MEM_CONTAINER}" >/dev/null 2>&1 || true
    docker compose start node-exporter >/dev/null 2>&1 || true
    echo "Stress containers removed (if they existed). node-exporter is running."
    ;;

  *)
    usage
    exit 1
    ;;
esac
