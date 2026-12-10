"""Provider-agnostic LLM diagnosis layer.

Supported providers (set ``LLM_PROVIDER``):
  * gemini  - Google AI Studio / Gemini API
  * groq    - Groq's OpenAI-compatible API
  * ollama  - a local Ollama server (no API key needed)

Retry policy:
  * Up to 3 retries (4 attempts total) per model.
  * Retries happen on HTTP 429, 500 and 503, and on empty answers.
  * Backoff is 2s, 4s, 8s.
  * If the primary model still fails, an optional ``LLM_FALLBACK_MODEL`` is
    tried with the same policy before giving up.

If everything fails we return ``None``. The caller then stores and sends a
clear "AI unavailable" note, so the monitoring alert itself is never lost.
"""

import logging
import time
from typing import Optional

import httpx

from .config import settings

logger = logging.getLogger(__name__)

# Retry only for transient provider/server problems and empty completions.
RETRYABLE_STATUS_CODES = {429, 500, 503}
RETRY_DELAYS_SECONDS = (2, 4, 8)
MAX_OUTPUT_TOKENS = 1024

SYSTEM_PROMPT = (
    "You are a senior Network Operations Center (NOC) engineer with 15 years "
    "of experience in Linux, networking, monitoring and incident response. "
    "You are calm, specific and practical. You never invent metrics that were "
    "not provided. You always give safe, reversible steps first."
)

PROMPT_TEMPLATE = """A monitoring alert has fired. Diagnose it for the on-call engineer.

ALERT DETAILS
- Source: {source}
- Alert name: {alert_name}
- Host / instance: {host}
- Reported severity: {severity}
- Summary: {summary}
- Alert started at (UTC): {starts_at}
- Additional labels: {labels}

Respond in EXACTLY this format (plain text, no markdown tables):

LIKELY ROOT CAUSE: <one or two sentences>
IMPACT: <who or what is affected, one or two sentences>
SEVERITY: <P1, P2, P3 or P4>
RUNBOOK STEPS:
1. <first safe check or action>
2. <next step>
3. <next step>
4. <optional step>
5. <optional verification / escalation step>

Rules:
- Give 3 to 5 numbered runbook steps, each on its own line.
- Prefer read-only checks before changes.
- Include the exact command to run where it helps.
- Keep the whole answer under 220 words.
"""


class LLMHttpError(RuntimeError):
    """An HTTP error from the provider, with the status code preserved."""

    def __init__(self, provider: str, status_code: int, body: str) -> None:
        self.status_code = status_code
        super().__init__(f"{provider} HTTP {status_code}: {body[:300]}")


def _stringify_labels(raw: dict) -> str:
    """Turn the alert's label dictionary into a short comma separated line."""
    labels = raw.get("labels") if isinstance(raw, dict) else None
    if not isinstance(labels, dict) or not labels:
        return "(none)"
    return ", ".join(f"{key}={value}" for key, value in sorted(labels.items()))[:800]


def build_prompt(incident: dict) -> str:
    """Fill the prompt template with one incident's details."""
    return PROMPT_TEMPLATE.format(
        source=incident.get("source", "unknown"),
        alert_name=incident.get("alert_name", "unknown"),
        host=incident.get("host", "unknown"),
        severity=incident.get("severity", "P3"),
        summary=incident.get("summary", ""),
        starts_at=incident.get("starts_at") or incident.get("detected_at", "unknown"),
        labels=_stringify_labels(incident.get("raw_payload") or {}),
    )


def _clean(text: str) -> str:
    """Remove accidental markdown fences and trim to a sane size."""
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        # Drop the opening ```lang line and the closing ``` line, if present.
        if lines:
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    return cleaned[:4000]


def _raise_for_status(provider: str, response: httpx.Response) -> None:
    """Raise our own error type so the retry loop can inspect the status code."""
    if response.status_code >= 400:
        raise LLMHttpError(provider, response.status_code, response.text)


def _call_gemini(client: httpx.Client, prompt: str, model: str) -> str:
    """Call the Gemini generateContent endpoint for one model."""
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent"
    )
    response = client.post(
        url,
        headers={"x-goog-api-key": settings.llm_api_key},
        json={
            "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.2,
                "maxOutputTokens": MAX_OUTPUT_TOKENS,
            },
        },
    )
    _raise_for_status("Gemini", response)

    data = response.json()
    return data["candidates"][0]["content"]["parts"][0]["text"]


def _call_groq(client: httpx.Client, prompt: str, model: str) -> str:
    """Call Groq's OpenAI-compatible chat completions endpoint."""
    response = client.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {settings.llm_api_key}"},
        json={
            "model": model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.2,
            "max_tokens": MAX_OUTPUT_TOKENS,
        },
    )
    _raise_for_status("Groq", response)

    data = response.json()
    return data["choices"][0]["message"]["content"]


def _call_ollama(client: httpx.Client, prompt: str, model: str) -> str:
    """Call a local Ollama server (chat API, non-streaming)."""
    url = settings.ollama_base_url.rstrip("/") + "/api/chat"
    response = client.post(
        url,
        json={
            "model": model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            "stream": False,
            "options": {
                "temperature": 0.2,
                "num_predict": MAX_OUTPUT_TOKENS,
            },
        },
    )
    _raise_for_status("Ollama", response)

    data = response.json()
    return data["message"]["content"]


def _request_diagnosis(provider: str, model: str, prompt: str) -> str:
    """Make one request to the selected provider and return raw text."""
    with httpx.Client(timeout=settings.llm_timeout) as client:
        if provider == "gemini":
            return _call_gemini(client, prompt, model)
        if provider == "groq":
            return _call_groq(client, prompt, model)
        if provider == "ollama":
            return _call_ollama(client, prompt, model)
    raise ValueError(f"Unknown LLM provider: {provider}")


def _diagnose_with_model(provider: str, model: str, prompt: str) -> Optional[str]:
    """Try one model up to 4 times (initial attempt + 3 retries)."""
    total_attempts = len(RETRY_DELAYS_SECONDS) + 1

    for attempt in range(1, total_attempts + 1):
        try:
            raw_answer = _request_diagnosis(provider, model, prompt)
            answer = _clean(raw_answer)
            if answer:
                logger.info(
                    "LLM diagnosis received from %s (model=%s, attempt %s/%s, %s chars)",
                    provider,
                    model,
                    attempt,
                    total_attempts,
                    len(answer),
                )
                return answer

            # An empty completion is treated as a retryable failure.
            logger.warning(
                "LLM returned an empty answer (provider=%s, model=%s, attempt %s/%s)",
                provider,
                model,
                attempt,
                total_attempts,
            )
        except LLMHttpError as exc:
            if exc.status_code not in RETRYABLE_STATUS_CODES:
                logger.warning(
                    "LLM request failed with a non-retryable error (model=%s): %s",
                    model,
                    exc,
                )
                return None
            logger.warning(
                "LLM transient error (provider=%s, model=%s, attempt %s/%s): %s",
                provider,
                model,
                attempt,
                total_attempts,
                exc,
            )
        except Exception as exc:  # timeout, bad JSON, unknown provider, ...
            logger.warning(
                "LLM request failed (provider=%s, model=%s): %s",
                provider,
                model,
                exc,
            )
            return None

        # Sleep 2s, 4s, 8s between attempts. No sleep after the last attempt.
        if attempt < total_attempts:
            delay = RETRY_DELAYS_SECONDS[attempt - 1]
            logger.info(
                "Retrying LLM in %s second(s) (next attempt %s/%s)",
                delay,
                attempt + 1,
                total_attempts,
            )
            time.sleep(delay)

    logger.warning(
        "LLM gave up after %s attempts (provider=%s, model=%s)",
        total_attempts,
        provider,
        model,
    )
    return None


def diagnose(incident: dict) -> Optional[str]:
    """Ask the configured LLM for a diagnosis. Returns None on any failure."""
    provider = settings.llm_provider.lower()

    if not settings.llm_available:
        logger.info(
            "LLM disabled: provider=%s has no API key configured (or is unknown)",
            provider,
        )
        return None

    if not settings.llm_model:
        logger.warning("LLM disabled: no model configured for provider %s", provider)
        return None

    prompt = build_prompt(incident)

    # Primary model first, then an optional fallback model (same provider).
    models = [settings.llm_model]
    if settings.llm_fallback_model and settings.llm_fallback_model != settings.llm_model:
        models.append(settings.llm_fallback_model)

    for index, model in enumerate(models, start=1):
        logger.info(
            "Requesting LLM diagnosis (provider=%s, model=%s, model %s/%s)",
            provider,
            model,
            index,
            len(models),
        )
        answer = _diagnose_with_model(provider, model, prompt)
        if answer:
            return answer

        if index < len(models):
            logger.warning(
                "Primary model %s failed; trying fallback model %s",
                settings.llm_model,
                settings.llm_fallback_model,
            )

    logger.warning("All LLM attempts failed; using the fallback note")
    return None
