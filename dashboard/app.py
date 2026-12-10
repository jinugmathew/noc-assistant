"""NOC Assistant dashboard (Streamlit).

The dashboard only talks to the FastAPI service over HTTP, so it never touches
SQLite directly. It auto-refreshes every 30 seconds to show fresh MTTD/MTTR and
incident data.

Run inside Docker Compose; for local development:
    streamlit run dashboard/app.py
"""

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Optional

import pandas as pd
import requests
import streamlit as st
from streamlit_autorefresh import st_autorefresh

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
API_BASE_URL = os.getenv("API_BASE_URL", "http://localhost:8000").rstrip("/")
RUNBOOK_DIR = Path(os.getenv("RUNBOOK_DIR", "runbooks"))

SEVERITIES = ["P1", "P2", "P3", "P4"]
SEVERITY_EMOJI = {"P1": "🚨", "P2": "⚠️", "P3": "🔔", "P4": "ℹ️"}

# Map alert names to the runbook that should be shown next to the diagnosis.
RUNBOOK_FILES = {
    "highcpu": "01-high-cpu.md",
    "highmemory": "02-high-memory.md",
    "diskfull": "03-disk-full.md",
    "instancedown": "04-instance-down.md",
    "highlatency": "05-high-latency.md",
    "uptimekuma": "04-instance-down.md",
}

st.set_page_config(
    page_title="NOC Assistant",
    page_icon="🛰️",
    layout="wide",
    initial_sidebar_state="expanded",
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def api_get(path: str, params: Optional[dict] = None) -> tuple[Optional[dict], Optional[str]]:
    """GET JSON from the API. Returns (data, error_message)."""
    try:
        response = requests.get(f"{API_BASE_URL}{path}", params=params, timeout=10)
        response.raise_for_status()
        return response.json(), None
    except requests.RequestException as exc:
        return None, str(exc)


def human_duration(seconds: Optional[float]) -> str:
    """Short human readable duration, e.g. 3725 -> '1h 2m'."""
    if seconds is None:
        return "—"
    total = max(0, int(seconds))
    if total < 60:
        return f"{total}s"
    minutes, sec = divmod(total, 60)
    if minutes < 60:
        return f"{minutes}m {sec}s" if sec else f"{minutes}m"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    days, hours = divmod(hours, 24)
    return f"{days}d {hours}h" if hours else f"{days}d"


def format_timestamp(value: Optional[str]) -> str:
    """Format an ISO timestamp from the API as 'YYYY-MM-DD HH:MM UTC'."""
    if not value:
        return "—"
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return str(value)
    return parsed.strftime("%Y-%m-%d %H:%M UTC")


def pick_runbook(alert_name: str) -> Optional[str]:
    """Find the matching runbook filename for an alert name."""
    lowered = (alert_name or "").lower()
    for keyword, filename in RUNBOOK_FILES.items():
        if keyword in lowered:
            return filename
    return None


# ---------------------------------------------------------------------------
# Page header
# ---------------------------------------------------------------------------
st.title("🛰️ NOC Assistant")
st.caption("Monitoring → detection → AI diagnosis → Telegram alert → MTTD / MTTR")

# ---------------------------------------------------------------------------
# Sidebar controls
# ---------------------------------------------------------------------------
with st.sidebar:
    st.header("Controls")
    auto_refresh_enabled = st.toggle("Auto-refresh every 30 s", value=True)
    if st.button("🔄 Refresh now", use_container_width=True):
        st.rerun()
    st.divider()

    severity_filter = st.multiselect("Severity", SEVERITIES, default=SEVERITIES)
    status_filter = st.radio("Status", ["All", "Open", "Resolved"], horizontal=True)

    st.divider()
    st.subheader("Tool links")
    st.markdown(
        "- [API health](http://localhost:8000/health)\n"
        "- [API docs](http://localhost:8000/docs)\n"
        "- [Prometheus](http://localhost:9090)\n"
        "- [Alertmanager](http://localhost:9093)\n"
        "- [Uptime Kuma](http://localhost:3001)"
    )

# Auto-refresh is a component that triggers a rerun. Only mount it when enabled.
if auto_refresh_enabled:
    st_autorefresh(interval=30_000, key="noc_autorefresh")

# ---------------------------------------------------------------------------
# Load data
# ---------------------------------------------------------------------------
stats, stats_error = api_get("/stats")
health, _ = api_get("/health")

with st.sidebar:
    st.divider()
    st.subheader("Stack status")
    if health:
        st.success("NOC API: reachable")
        st.caption(
            f"LLM: {health.get('llm_provider', '?')} "
            f"({'ready' if health.get('llm_available') else 'not configured'})"
        )
        st.caption(
            "Telegram: "
            + ("configured ✅" if health.get("telegram_configured") else "not configured ⚠️")
        )
    else:
        st.error("NOC API: unreachable")

if stats is None:
    st.error("Cannot reach the NOC API. Is the stack running?")
    st.code("docker compose up -d --build", language="powershell")
    st.caption(f"API URL: {API_BASE_URL}")
    if stats_error:
        st.caption(f"Error: {stats_error}")
    st.stop()

totals = stats.get("totals", {})
open_by_severity = stats.get("open_by_severity", {})
incidents = stats.get("incidents", [])

p1_open = int(open_by_severity.get("P1", 0))
if p1_open:
    st.error(
        f"🚨 {p1_open} P1 incident(s) are open. "
        "Check Telegram for the AI diagnosis and follow the runbook."
    )

# ---------------------------------------------------------------------------
# KPI row
# ---------------------------------------------------------------------------
col1, col2, col3, col4, col5 = st.columns(5)

col1.metric(
    "Open incidents",
    totals.get("open", 0),
    f"{p1_open} P1" if p1_open else None,
    delta_color="inverse",
)
col2.metric("Resolved incidents", totals.get("resolved", 0))
col3.metric("Avg MTTD", human_duration(stats.get("mttd_seconds_avg")))
col4.metric("Avg MTTR", human_duration(stats.get("mttr_seconds_avg")))
col5.metric(
    "SLA breaches",
    stats.get("sla_breaches", 0),
    f"{stats.get('sla_breaches_open', 0)} still open"
    if stats.get("sla_breaches_open")
    else None,
    delta_color="inverse",
)

st.caption(
    "MTTD = alert start → detection stored by noc-api. "
    "MTTR = detection → resolved. "
    "SLA: P1 ≤ 1 h, P2 ≤ 4 h (open + resolved incidents count)."
)

# ---------------------------------------------------------------------------
# Charts
# ---------------------------------------------------------------------------
chart_left, chart_right = st.columns([2, 1])

with chart_left:
    st.subheader("Incidents per day")
    per_day = stats.get("per_day") or []
    if per_day:
        day_df = pd.DataFrame(per_day).set_index("date")
        day_df = day_df.rename(columns={"open": "Open", "resolved": "Resolved"})
        st.bar_chart(day_df[["Open", "Resolved"]])
        st.caption("Grouped by the UTC date on which the incident was detected.")
    else:
        st.info("No incidents yet. Run the simulator or the test script to create one.")

with chart_right:
    st.subheader("Open by severity")
    severity_df = pd.DataFrame(
        {
            "Severity": SEVERITIES,
            "Open": [int(open_by_severity.get(level, 0)) for level in SEVERITIES],
        }
    ).set_index("Severity")
    st.bar_chart(severity_df)

# ---------------------------------------------------------------------------
# Incident list
# ---------------------------------------------------------------------------
st.subheader("Incidents")

filtered = [
    incident
    for incident in incidents
    if incident.get("severity") in severity_filter
    and (status_filter == "All" or incident.get("status") == status_filter.lower())
]

if not filtered:
    st.info("No incidents match the current filters.")
else:
    rows = []
    for incident in filtered:
        sla_limit = incident.get("sla_limit_seconds")
        if sla_limit is None:
            sla_text = "n/a"
        elif incident.get("sla_breach"):
            sla_text = "⚠️ breached"
        else:
            sla_text = f"≤ {human_duration(sla_limit)}"

        rows.append(
            {
                "ID": incident.get("id"),
                "Detected (UTC)": format_timestamp(incident.get("detected_at")),
                "Severity": f"{SEVERITY_EMOJI.get(incident.get('severity'), '')} {incident.get('severity')}",
                "Status": incident.get("status"),
                "Alert": incident.get("alert_name"),
                "Host": incident.get("host"),
                "Source": incident.get("source"),
                "MTTD": human_duration(incident.get("mttd_seconds")),
                "Duration / MTTR": human_duration(incident.get("duration_seconds")),
                "SLA": sla_text,
            }
        )

    table_df = pd.DataFrame(rows)
    st.dataframe(table_df, use_container_width=True, hide_index=True)

    # -----------------------------------------------------------------------
    # Detail / AI diagnosis viewer
    # -----------------------------------------------------------------------
    st.subheader("Incident detail & AI diagnosis")

    labels = [
        f"#{incident['id']} · {incident['severity']} · {incident['alert_name']} · {incident['host']}"
        for incident in filtered
    ]
    selected_label = st.selectbox("Choose an incident to inspect", labels)
    selected = filtered[labels.index(selected_label)]

    st.markdown(
        f"### {SEVERITY_EMOJI.get(selected.get('severity'), '🔔')} "
        f"{selected.get('severity')} — {selected.get('alert_name')}"
    )
    st.write(selected.get("summary") or "No summary provided.")

    detail_left, detail_right = st.columns([2, 1])

    with detail_left:
        st.markdown("**🤖 AI diagnosis**")
        diagnosis = selected.get("ai_diagnosis") or "No diagnosis stored for this incident."
        if "AI unavailable" in diagnosis:
            st.warning(diagnosis)
        else:
            st.markdown(diagnosis)

        runbook_name = pick_runbook(str(selected.get("alert_name") or ""))
        if runbook_name:
            runbook_path = RUNBOOK_DIR / runbook_name
            with st.expander(f"📘 Runbook: {runbook_name}"):
                if runbook_path.exists():
                    st.markdown(runbook_path.read_text(encoding="utf-8"))
                else:
                    st.info(
                        f"Runbook not found at {runbook_path}. "
                        "Mount the runbooks/ folder into the dashboard container."
                    )

    with detail_right:
        st.markdown("**Metadata**")
        st.write(
            {
                "Status": selected.get("status"),
                "Severity": selected.get("severity"),
                "Host": selected.get("host"),
                "Source": selected.get("source"),
                "Detected": format_timestamp(selected.get("detected_at")),
                "Resolved": format_timestamp(selected.get("resolved_at")),
                "MTTD": human_duration(selected.get("mttd_seconds")),
                "MTTR / duration": human_duration(selected.get("duration_seconds")),
                "SLA limit": human_duration(selected.get("sla_limit_seconds")),
                "SLA breach": "⚠️ yes" if selected.get("sla_breach") else "no",
            }
        )

        raw_payload = selected.get("raw_payload")
        if raw_payload:
            with st.expander("Raw alert payload"):
                try:
                    st.json(json.loads(raw_payload))
                except (TypeError, ValueError):
                    st.code(str(raw_payload))

st.divider()
last_updated = format_timestamp(stats.get("generated_at"))
refresh_note = "auto-refresh every 30 s" if auto_refresh_enabled else "auto-refresh paused"
st.caption(f"Data from {API_BASE_URL} · generated {last_updated} · {refresh_note}")
