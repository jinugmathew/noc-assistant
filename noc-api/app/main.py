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
import re
import secrets
from contextlib import asynccontextmanager, suppress
from urllib.parse import urlparse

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


class _StripQueryStringFilter(logging.Filter):
    """Remove query strings from log records.

    Uvicorn's access log includes the request path, and the SNS webhook carries
    its shared secret in ``?token=...``. Dropping every query string keeps the
    token out of logs even for requests we never handle ourselves.
    """

    _QUERY_RE = re.compile(r"\?[^\s\"']*")

    @classmethod
    def _clean(cls, value):
        return cls._QUERY_RE.sub("", value) if isinstance(value, str) else value

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = self._clean(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(self._clean(arg) for arg in record.args)
        elif isinstance(record.args, dict):
            record.args = {key: self._clean(value) for key, value in record.args.items()}
        return True


logging.getLogger("uvicorn.access").addFilter(_StripQueryStringFilter())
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


def _sns_forbidden() -> JSONResponse:
    """Return a generic 403 without revealing which check failed."""
    return JSONResponse(
        status_code=403,
        content={"status": "error", "detail": "Forbidden"},
    )


def _token_matches(provided: str, expected: str) -> bool:
    """Compare the SNS query token in constant time.

    An empty configured token always fails, so the endpoint is closed by
    default until ``SNS_WEBHOOK_TOKEN`` is set.
    """
    if not expected:
        return False
    return secrets.compare_digest(
        provided.encode("utf-8"), expected.encode("utf-8")
    )


def _is_allowed_subscribe_url(url: str) -> bool:
    """Only allow HTTPS SubscribeURLs on an *.amazonaws.com host."""
    if not url:
        return False
    try:
        parsed = urlparse(url)
        return (
            parsed.scheme == "https"
            and bool(parsed.hostname)
            and parsed.hostname.endswith(".amazonaws.com")
            and parsed.port in (None, 443)
        )
    except ValueError:
        return False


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

    The request must include ``?token=<SNS_WEBHOOK_TOKEN>`` and the message's
    ``TopicArn`` must exactly match ``SNS_TOPIC_ARN``; otherwise we return 403.

    SNS sends a ``SubscriptionConfirmation`` first. By default we log it but do
    NOT visit the SubscribeURL, because this demo should never create or change
    cloud resources. Set ``SNS_AUTO_CONFIRM=true`` if you really want that.
    """
    provided_token = request.query_params.get("token") or ""
    if not _token_matches(provided_token, settings.sns_webhook_token):
        logger.warning("SNS webhook rejected: missing or invalid token")
        return _sns_forbidden()

    payload = await _read_json(request)
    if payload is None:
        return JSONResponse(status_code=400, content={"status": "error", "detail": "Invalid JSON body"})

    topic_arn = str(payload.get("TopicArn") or "").strip()
    if not settings.sns_topic_arn or topic_arn != settings.sns_topic_arn:
        logger.warning("SNS webhook rejected: unexpected topic ARN")
        return _sns_forbidden()

    message_type = str(
        payload.get("Type") or request.headers.get("x-amz-sns-message-type") or ""
    )

    if message_type == "SubscriptionConfirmation":
        subscribe_url = str(payload.get("SubscribeURL") or "")
        logger.info(
            "SNS SubscriptionConfirmation received (auto_confirm=%s)",
            settings.sns_auto_confirm,
        )
        if settings.sns_auto_confirm:
            # Never fetch arbitrary URLs: HTTPS + *.amazonaws.com only, and no
            # redirects (a redirect could point at an internal service).
            if not _is_allowed_subscribe_url(subscribe_url):
                logger.warning(
                    "SNS subscription confirmation skipped: SubscribeURL is not "
                    "an allowed AWS HTTPS URL"
                )
                return JSONResponse(
                    status_code=400,
                    content={"status": "error", "detail": "SubscribeURL is not allowed"},
                )

            try:
                async with httpx.AsyncClient(
                    timeout=15, follow_redirects=False
                ) as client:
                    response = await client.get(subscribe_url)

                if not response.is_success:
                    logger.error(
                        "SNS subscription confirmation failed with HTTP %s",
                        response.status_code,
                    )
                    return JSONResponse(
                        status_code=502,
                        content={
                            "status": "error",
                            "detail": "Could not confirm subscription",
                        },
                    )

                logger.info("SNS subscription confirmed")
                return {"status": "subscription_confirmed"}
            except Exception as exc:
                # Log only the exception type: messages can contain the URL.
                logger.error(
                    "SNS subscription confirmation failed (%s)",
                    type(exc).__name__,
                )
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
    # Every request must still carry a valid token and TopicArn.
    events = parse_sns(payload)
    if events:
        background_tasks.add_task(process_events, events)

    logger.info("SNS webhook: %s alert(s) accepted", len(events))
    return {
        "status": "accepted",
        "count": len(events),
        "alerts": [event.as_public_dict() for event in events],
    }
