"""Central configuration for the NOC API.

Every value comes from an environment variable, so nothing secret is ever
hardcoded. Docker Compose injects the values from your local ``.env`` file
(see ``.env.example`` at the project root).
"""

import os
from dataclasses import dataclass


# Sensible default model per provider. Override with LLM_MODEL if you like.
DEFAULT_MODELS = {
    "gemini": "gemini-2.5-flash",
    "groq": "llama-3.3-70b-versatile",
    "ollama": "llama3.1",
}


def _env(name: str, default: str = "") -> str:
    """Read a string environment variable, trimming accidental whitespace."""
    return os.getenv(name, default).strip()


def _env_bool(name: str, default: bool = False) -> bool:
    """Read a boolean environment variable (true/1/yes/on)."""
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_float(name: str, default: float) -> float:
    """Read a float environment variable, falling back safely on bad input."""
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class Settings:
    """Immutable snapshot of the runtime configuration."""

    database_path: str
    llm_provider: str
    llm_api_key: str
    llm_model: str
    llm_fallback_model: str
    llm_timeout: float
    ollama_base_url: str
    telegram_bot_token: str
    telegram_chat_id: str
    telegram_polling: bool
    sns_auto_confirm: bool
    sns_webhook_token: str
    sns_topic_arn: str
    log_level: str
    app_version: str = "1.0.0"

    @property
    def llm_available(self) -> bool:
        """True when the selected provider has enough config to be called."""
        provider = self.llm_provider.lower()
        if provider == "ollama":
            # Ollama runs locally and does not use an API key.
            return True
        if provider in ("gemini", "groq"):
            return bool(self.llm_api_key)
        return False


def _load_settings() -> Settings:
    """Build settings from the current environment."""
    provider = _env("LLM_PROVIDER", "gemini").lower()
    model = _env("LLM_MODEL") or DEFAULT_MODELS.get(provider, "")

    return Settings(
        database_path=_env("DATABASE_PATH", "./data/noc.db"),
        llm_provider=provider,
        llm_api_key=_env("LLM_API_KEY"),
        llm_model=model,
        llm_fallback_model=_env("LLM_FALLBACK_MODEL"),
        llm_timeout=_env_float("LLM_TIMEOUT_SECONDS", 25.0),
        ollama_base_url=_env("OLLAMA_BASE_URL", "http://host.docker.internal:11434"),
        telegram_bot_token=_env("TELEGRAM_BOT_TOKEN"),
        telegram_chat_id=_env("TELEGRAM_CHAT_ID"),
        telegram_polling=_env_bool("TELEGRAM_POLLING", True),
        sns_auto_confirm=_env_bool("SNS_AUTO_CONFIRM", False),
        sns_webhook_token=_env("SNS_WEBHOOK_TOKEN"),
        sns_topic_arn=_env("SNS_TOPIC_ARN"),
        log_level=_env("LOG_LEVEL", "INFO").upper(),
    )


# One shared settings object for the whole application.
settings = _load_settings()
