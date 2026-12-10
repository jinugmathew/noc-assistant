"""Telegram integration: incident notifications and /status, /incidents commands.

Configuration (environment variables):
  * TELEGRAM_BOT_TOKEN - from @BotFather
  * TELEGRAM_CHAT_ID   - your user id or a channel/group id
  * TELEGRAM_POLLING   - "true" to enable the command listener

The bot is entirely optional. If the token/chat id are empty, every function
becomes a no-op so the rest of the demo still works.
"""

import asyncio
import html
import logging
from typing import Optional

import httpx

from . import database
from .config import settings
from .severity import severity_emoji
from .utils import human_duration, parse_timestamp

logger = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org"


def is_configured() -> bool:
    """True only when both the token and the target chat id are present."""
    return bool(settings.telegram_bot_token and settings.telegram_chat_id)


def _short_ts(value: Optional[str]) -> str:
    """Format an ISO timestamp for Telegram (UTC, minute precision)."""
    parsed = parse_timestamp(value)
    if parsed is None:
        return "unknown"
    return parsed.strftime("%Y-%m-%d %H:%M UTC")


def _truncate(text: str, limit: int) -> str:
    """Trim long text so Telegram's 4096 character limit is never hit."""
    text = text or ""
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def format_incident_message(incident: dict) -> str:
    """Build the HTML alert message for a new incident."""
    severity = str(incident.get("severity") or "P3")
    emoji = severity_emoji(severity)

    alert_name = html.escape(str(incident.get("alert_name") or "Alert"))
    host = html.escape(str(incident.get("host") or "unknown"))
    source = html.escape(str(incident.get("source") or "unknown"))
    summary = html.escape(str(incident.get("summary") or "No summary provided"))
    diagnosis = html.escape(
        _truncate(str(incident.get("ai_diagnosis") or "AI diagnosis is still pending..."), 2600)
    )

    return (
        f"{emoji} <b>{severity} incident</b> — {alert_name}\n"
        f"<b>Host:</b> {host}\n"
        f"<b>Source:</b> {source}\n"
        f"<b>Detected:</b> {_short_ts(incident.get('detected_at'))}\n"
        f"<b>Summary:</b> {summary}\n"
        "\n"
        "🤖 <b>AI diagnosis</b>\n"
        f"<pre>{diagnosis}</pre>\n"
        "\n"
        "<i>Reply /status or /incidents for more.</i>"
    )


def format_resolved_message(incident: dict) -> str:
    """Build the HTML recovery message for a resolved incident."""
    severity = str(incident.get("severity") or "P3")
    alert_name = html.escape(str(incident.get("alert_name") or "Alert"))
    host = html.escape(str(incident.get("host") or "unknown"))
    duration = incident.get("duration_human") or human_duration(
        incident.get("duration_seconds")
    )

    return (
        f"✅ <b>Resolved</b> — {alert_name}\n"
        f"<b>Host:</b> {host}\n"
        f"<b>Severity:</b> {severity}\n"
        f"<b>Time to resolve:</b> {duration}\n"
        f"<b>Detected:</b> {_short_ts(incident.get('detected_at'))}\n"
        f"<b>Resolved:</b> {_short_ts(incident.get('resolved_at'))}"
    )


async def _send_message(
    text: str,
    *,
    chat_id: Optional[str] = None,
    parse_mode: Optional[str] = "HTML",
) -> bool:
    """Send one message through the Telegram Bot API. Never raises."""
    target = chat_id or settings.telegram_chat_id
    if not settings.telegram_bot_token or not target:
        logger.debug("Telegram not configured; skipping message")
        return False

    url = f"{TELEGRAM_API}/bot{settings.telegram_bot_token}/sendMessage"
    payload = {
        "chat_id": target,
        "text": _truncate(text, 4000),
        "disable_web_page_preview": True,
    }
    if parse_mode:
        payload["parse_mode"] = parse_mode

    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(url, json=payload)
        if response.status_code >= 400:
            # Log the API's explanation, but never the URL (it contains the token).
            try:
                detail = response.json().get("description", "")
            except ValueError:
                detail = response.text[:200]
            logger.warning(
                "Telegram sendMessage failed: HTTP %s %s",
                response.status_code,
                detail,
            )
            return False
        return True
    except Exception as exc:
        logger.warning("Telegram sendMessage error: %s", exc)
        return False


async def notify_incident(incident: dict) -> bool:
    """Send a new-incident alert to the configured chat."""
    return await _send_message(format_incident_message(incident))


async def notify_resolved(incident: dict) -> bool:
    """Send a recovery notification to the configured chat."""
    return await _send_message(format_resolved_message(incident))


def _is_allowed_chat(chat_id: object, chat: dict) -> bool:
    """Only answer commands from the configured chat (or its username).

    Without this check, anyone who finds a public bot could read incident
    summaries. The configured chat id can be numeric (``123``) or a public
    channel username (``@mychannel``).
    """
    configured = settings.telegram_chat_id.lstrip("@").lower()
    if str(chat_id).lower() == configured:
        return True
    username = str(chat.get("username") or "").lower()
    return bool(username) and username == configured


def build_command_reply(text: str) -> str:
    """Return the reply for a Telegram command message."""
    command = text.strip().split()[0].split("@")[0].lower()

    if command == "/status":
        stats = database.get_stats()
        totals = stats["totals"]
        open_by = stats["open_by_severity"]
        mttd = human_duration(stats.get("mttd_seconds_avg"))
        mttr = human_duration(stats.get("mttr_seconds_avg"))
        return (
            "🛰️ NOC Assistant status\n"
            f"Open incidents: {totals['open']}\n"
            f"  P1: {open_by.get('P1', 0)}  P2: {open_by.get('P2', 0)}  "
            f"P3: {open_by.get('P3', 0)}  P4: {open_by.get('P4', 0)}\n"
            f"Resolved incidents: {totals['resolved']}\n"
            f"Average MTTD: {mttd}\n"
            f"Average MTTR: {mttr}\n"
            f"SLA breaches: {stats.get('sla_breaches', 0)}"
        )

    if command == "/incidents":
        incidents = database.list_incidents(limit=8)
        if not incidents:
            return "No incidents recorded yet."
        lines = ["🗂️ Latest incidents:"]
        for incident in incidents:
            lines.append(
                f"#{incident['id']} [{incident['severity']}] {incident['status']} "
                f"{_short_ts(incident.get('detected_at'))}\n"
                f"   {incident['alert_name']} @ {incident['host']}"
            )
        return _truncate("\n".join(lines), 3900)

    return (
        "NOC Assistant commands:\n"
        "/status - open incidents and MTTD/MTTR\n"
        "/incidents - last 8 incidents"
    )


async def poll_commands() -> None:
    """Long-poll Telegram for /status and /incidents. Runs in the background."""
    logger.info("Telegram command polling started")
    offset: Optional[int] = None
    # Read timeout must be longer than the long-poll timeout we send (25s).
    timeout = httpx.Timeout(45.0, connect=10.0)

    async with httpx.AsyncClient(timeout=timeout) as client:
        while True:
            params = {"timeout": 25, "allowed_updates": '["message"]'}
            if offset is not None:
                params["offset"] = offset

            try:
                url = f"{TELEGRAM_API}/bot{settings.telegram_bot_token}/getUpdates"
                response = await client.get(url, params=params)
                data = response.json()

                if not data.get("ok"):
                    logger.warning(
                        "Telegram getUpdates failed: %s",
                        data.get("description", "unknown error"),
                    )
                    await asyncio.sleep(10)
                    continue

                for update in data.get("result", []):
                    offset = int(update.get("update_id", 0)) + 1
                    message = update.get("message") or {}
                    chat = message.get("chat") or {}
                    chat_id = chat.get("id")
                    text = (message.get("text") or "").strip()

                    if not chat_id or not text.startswith("/"):
                        continue
                    if not _is_allowed_chat(chat_id, chat):
                        logger.warning("Ignoring Telegram command from an unauthorised chat")
                        continue

                    try:
                        reply = build_command_reply(text)
                    except Exception:
                        logger.exception("Failed to build command reply")
                        reply = "Sorry, something went wrong while reading incidents."

                    await _send_message(reply, chat_id=str(chat_id), parse_mode=None)
                    logger.info("Answered Telegram command %s", text.split()[0])

            except asyncio.CancelledError:
                logger.info("Telegram polling stopped")
                raise
            except Exception as exc:
                logger.warning("Telegram polling error: %s", exc)
                await asyncio.sleep(5)
