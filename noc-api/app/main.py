"""FastAPI entrypoint for the NOC Assistant.

Endpoints:
  GET  /health                  - liveness + configuration summary
  GET  /incidents               - list incidents (filters: status, severity, limit)
  GET  /incidents/{id}          - one incident
  GET  /stats                   - dashboard aggregates (MTTD, MTTR, SLA, per day)
  POST /webhook/alertmanager    - Prometheus Alertmanager webhook
  POST /webhook/uptimekuma      - Uptime Kuma notification webhook
  POST /webhook/sns             - AWS SNS notifications (incl. subscription confirm)
"""

import asyncio
import logging
from contextlib import asynccontextmanager, suppress

import httpx
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from . import database, telegram
from .config import settings
from .processor import process_events
from .utils import utc_now_iso
from .webhooks import parse_alertmanager, parse_sns, parse_uptimekuma

# Basic logging setup. Do not log tokens or API keys anywhere.
logging.basicConfig(
    level=getattr(logging, settings.log_level, logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s - %(message)s",
)
# httpx/httpcore log full request URLs at INFO level. Telegram URLs contain the
# bot token, so force these loggers to WARNING (or higher) to keep it out of logs.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger("noc-api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialise the DB and (optionally) start the Telegram command listener."""
    database.init_db()
    logger.info("Database ready at %s", settings.database_path)
    logger.info(
        "LLM provider=%s model=%s available=%s",
        settings.llm_provider,
        settings.llm_model or "(none)",
        settings.llm_available,
    )
    logger.info(
        "Telegram configured=%s polling=%s",
        telegram.is_configured(),
        settings.telegram_polling,
    )

    telegram_task = None
    if settings.telegram_polling and telegram.is_configured():
        telegram_task = asyncio.create_task(telegram.poll_commands())

    try:
        yield
    finally:
        if telegram_task is not None:
            telegram_task.cancel()
            with suppress(asyncio.CancelledError):
                await telegram_task


app = FastAPI(
    title="NOC Assistant API",
    description="Receives monitoring alerts, adds an AI diagnosis and notifies Telegram.",
    version=settings.app_version,
    lifespan=lifespan,
)


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------
async def _read_json(request: Request) -> dict | None:
    """Read a JSON object from the request, returning None for bad input."""
    try:
        payload = await request.json()
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


# ---------------------------------------------------------------------------
# Health and read endpoints
# ---------------------------------------------------------------------------
@app.get("/")
def root() -> dict:
    """Tiny landing page so people know the API is alive."""
    return {
        "service": "noc-assistant-api",
        "version": settings.app_version,
        "docs": "/docs",
        "health": "/health",
        "stats": "/stats",
        "incidents": "/incidents",
    }


@app.get("/health")
def health() -> dict:
    """Health check used by Docker Compose and manual testing."""
    db_ok = database.ping()
    return {
        "status": "ok" if db_ok else "degraded",
        "time": utc_now_iso(),
        "database": "ok" if db_ok else "error",
        "llm_provider": settings.llm_provider,
        "llm_model": settings.llm_model,
        "llm_available": settings.llm_available,
        "telegram_configured": telegram.is_configured(),
        "telegram_polling": bool(settings.telegram_polling and telegram.is_configured()),
    }


@app.get("/incidents")
def get_incidents(
    status: str | None = Query(default=None),
    severity: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict:
    """List incidents, newest first. Optional status/severity filters."""
    if status is not None and status.lower() not in ("open", "resolved"):
        raise HTTPException(status_code=422, detail="status must be 'open' or 'resolved'")

    severity_value = severity.upper() if severity else None
    if severity_value is not None and severity_value not in ("P1", "P2", "P3", "P4"):
        raise HTTPException(status_code=422, detail="severity must be P1, P2, P3 or P4")

    incidents = database.list_incidents(
        status=status.lower() if status else None,
        severity=severity_value,
        limit=limit,
    )
    return {"count": len(incidents), "incidents": incidents}


@app.get("/incidents/{incident_id}")
def get_one_incident(incident_id: int) -> dict:
    """Fetch a single incident by id."""
    incident = database.get_incident(incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    return incident


@app.get("/stats")
def stats() -> dict:
    """Everything the Streamlit dashboard needs, in one request."""
    return database.get_stats()


# ---------------------------------------------------------------------------
# Webhooks
# ---------------------------------------------------------------------------
@app.post("/webhook/alertmanager", status_code=202)
async def alertmanager_webhook(
    request: Request, background_tasks: BackgroundTasks
) -> dict:
    """Receive Prometheus Alertmanager notifications (firing and resolved)."""
    payload = await _read_json(request)
    if payload is None:
        return JSONResponse(status_code=400, content={"status": "error", "detail": "Invalid JSON body"})

    events = parse_alertmanager(payload)
    if events:
        # Process after returning 202 so Alertmanager is never kept waiting for
        # a slow LLM request.
        background_tasks.add_task(process_events, events)

    logger.info("Alertmanager webhook: %s alert(s) accepted", len(events))
    return {
        "status": "accepted",
        "count": len(events),
        "alerts": [event.as_public_dict() for event in events],
    }


@app.post("/webhook/uptimekuma", status_code=202)
async def uptimekuma_webhook(
    request: Request, background_tasks: BackgroundTasks
) -> dict:
    """Receive Uptime Kuma notifications (down = firing, up = resolved)."""
    payload = await _read_json(request)
    if payload is None:
        return JSONResponse(status_code=400, content={"status": "error", "detail": "Invalid JSON body"})

    events = parse_uptimekuma(payload)
    if events:
        background_tasks.add_task(process_events, events)

    logger.info("Uptime Kuma webhook: %s alert(s) accepted", len(events))
    return {
        "status": "accepted" if events else "ignored",
        "count": len(events),
        "alerts": [event.as_public_dict() for event in events],
    }


@app.post("/webhook/sns", status_code=202)
async def sns_webhook(request: Request, background_tasks: BackgroundTasks) -> dict:
    """Receive AWS SNS messages.

    SNS sends a ``SubscriptionConfirmation`` first. By default we log it but do
    NOT visit the SubscribeURL, because this demo should never create or change
    cloud resources. Set ``SNS_AUTO_CONFIRM=true`` if you really want that.
    """
    payload = await _read_json(request)
    if payload is None:
        return JSONResponse(status_code=400, content={"status": "error", "detail": "Invalid JSON body"})

    message_type = str(
        payload.get("Type") or request.headers.get("x-amz-sns-message-type") or ""
    )

    if message_type == "SubscriptionConfirmation":
        subscribe_url = payload.get("SubscribeURL")
        logger.info(
            "SNS SubscriptionConfirmation received for topic %s (auto_confirm=%s)",
            payload.get("TopicArn", "unknown"),
            settings.sns_auto_confirm,
        )
        if settings.sns_auto_confirm and subscribe_url:
            try:
                async with httpx.AsyncClient(timeout=15) as client:
                    response = await client.get(subscribe_url)
                response.raise_for_status()
                logger.info("SNS subscription confirmed")
                return {"status": "subscription_confirmed"}
            except Exception as exc:
                logger.error("SNS subscription confirmation failed: %s", exc)
                return JSONResponse(
                    status_code=502,
                    content={"status": "error", "detail": "Could not confirm subscription"},
                )

        return {
            "status": "confirmation_pending",
            "hint": (
                "SNS_AUTO_CONFIRM is false. Confirm the subscription manually in "
                "the AWS console, or set SNS_AUTO_CONFIRM=true deliberately."
            ),
        }

    if message_type == "UnsubscribeConfirmation":
        logger.info("SNS UnsubscribeConfirmation received; ignoring")
        return {"status": "ignored", "count": 0}

    # "Notification", or a raw alarm JSON posted by hand during testing.
    events = parse_sns(payload)
    if events:
        background_tasks.add_task(process_events, events)

    logger.info("SNS webhook: %s alert(s) accepted", len(events))
    return {
        "status": "accepted",
        "count": len(events),
        "alerts": [event.as_public_dict() for event in events],
    }
