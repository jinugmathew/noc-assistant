"""Core alert processing pipeline.

For every firing alert:
  1. de-duplicate it against open incidents,
  2. store it in SQLite,
  3. ask the LLM for a diagnosis (blocking call moved to a thread pool),
  4. save the diagnosis,
  5. send a Telegram alert.

For every resolved alert we close the matching open incident and send a short
recovery message. Every network failure is swallowed and logged: an LLM or
Telegram outage must never lose the incident itself.
"""

import logging

from starlette.concurrency import run_in_threadpool

from . import database, llm, telegram
from .models import AlertEvent
from .utils import utc_now_iso

logger = logging.getLogger(__name__)

AI_FALLBACK_MESSAGE = (
    "AI unavailable — manual triage required.\n"
    "Use the matching runbook in the runbooks/ folder, check the host's CPU, "
    "memory, disk and recent changes, then update the incident in Telegram."
)


async def process_event(event: AlertEvent) -> dict:
    """Process one firing or resolved alert and return the incident dict."""
    if event.resolved:
        return await _process_resolved(event)
    return await _process_firing(event)


async def _process_resolved(event: AlertEvent) -> dict:
    """Close the open incident matching this alert."""
    incident = database.resolve_open_incident(event.dedupe_key)

    if incident is None:
        logger.info(
            "Resolved alert %s (%s) had no open incident; storing it as resolved",
            event.alert_name,
            event.host,
        )
        return database.insert_incident(
            source=event.source,
            alert_name=event.alert_name,
            host=event.host,
            severity=event.severity,
            summary=event.summary,
            dedupe_key=event.dedupe_key,
            ai_diagnosis="Resolved before an open incident was recorded.",
            # No reliable "started at" here (it could be a zero-value date),
            # so leave MTTD empty for this orphan record.
            starts_at=None,
            raw_payload=event.raw,
            status="resolved",
        )

    logger.info("Resolved incident #%s (%s)", incident["id"], incident["alert_name"])
    await telegram.notify_resolved(incident)
    return incident


async def _process_firing(event: AlertEvent) -> dict:
    """Create a new incident, diagnose it and notify Telegram."""
    existing = database.find_open_incident(event.dedupe_key)
    if existing is not None:
        logger.info(
            "Ignoring duplicate firing alert for incident #%s (%s)",
            existing["id"],
            existing["alert_name"],
        )
        # Keep the summary fresh if the source improved it.
        if event.summary and event.summary != existing.get("summary"):
            updated = database.update_incident(existing["id"], summary=event.summary)
            if updated:
                return updated
        return existing

    incident = database.insert_incident(
        source=event.source,
        alert_name=event.alert_name,
        host=event.host,
        severity=event.severity,
        summary=event.summary,
        dedupe_key=event.dedupe_key,
        starts_at=event.starts_at or utc_now_iso(),
        raw_payload=event.raw,
        status="open",
    )

    # The LLM call is synchronous; run it in a worker thread so the API stays
    # responsive while we wait for a response.
    try:
        diagnosis = await run_in_threadpool(llm.diagnose, incident)
    except Exception:
        logger.exception("Unexpected error while calling the LLM")
        diagnosis = None

    if not diagnosis:
        diagnosis = AI_FALLBACK_MESSAGE

    updated = database.update_incident(incident["id"], ai_diagnosis=diagnosis)
    incident = updated or {**incident, "ai_diagnosis": diagnosis}

    # Sending can fail silently (no token, Telegram down, ...). The incident is
    # already saved, which is what matters most.
    await telegram.notify_incident(incident)
    return incident


async def process_events(events: list[AlertEvent]) -> None:
    """Process a batch of alerts, isolating failures per alert."""
    for event in events:
        try:
            await process_event(event)
        except Exception:
            logger.exception(
                "Failed to process alert %s from %s", event.alert_name, event.source
            )
