"""Configuration, all from environment variables so the same image runs anywhere."""
import os


def _bool(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


class Settings:
    # --- core ---
    database_url: str = os.getenv("DATABASE_URL", "")
    admin_token: str = os.getenv("ADMIN_TOKEN", "dev-admin-token")
    enable_eval_hooks: bool = _bool("ENABLE_EVAL_HOOKS", "true")

    # --- providers ---
    groq_api_key: str = os.getenv("GROQ_API_KEY", "")
    groq_base_url: str = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1")
    groq_model: str = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")

    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "")
    gemini_base_url: str = os.getenv(
        "GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai"
    )
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")

    embed_model: str = os.getenv("EMBED_MODEL", "gemini-embedding-001")
    embed_dims: int = int(os.getenv("EMBED_DIMS", "768"))

    upstream_timeout_s: float = float(os.getenv("UPSTREAM_TIMEOUT_S", "60"))
    max_attempts_per_provider: int = int(os.getenv("MAX_ATTEMPTS_PER_PROVIDER", "2"))
    backoff_base_s: float = float(os.getenv("BACKOFF_BASE_S", "0.25"))
    circuit_fail_threshold: int = int(os.getenv("CIRCUIT_FAIL_THRESHOLD", "4"))
    circuit_open_seconds: float = float(os.getenv("CIRCUIT_OPEN_SECONDS", "20"))

    # --- money ---
    usd_to_inr: float = float(os.getenv("USD_TO_INR", "88"))
    # USD per 1M tokens, list prices, kept in one place so budgets are auditable
    price_usd_per_1m: dict = {
        "groq": {"in": 0.15, "out": 0.75},
        "gemini": {"in": 0.075, "out": 0.30},
    }

    # --- defaults for new teams ---
    default_rpm: int = int(os.getenv("DEFAULT_RPM", "120"))
    default_budget_inr: float = float(os.getenv("DEFAULT_BUDGET_INR", "500"))
    default_monthly_tokens: int = int(os.getenv("DEFAULT_MONTHLY_TOKENS", "5000000"))

    # --- cache ---
    cache_threshold: float = float(os.getenv("CACHE_THRESHOLD", "0.93"))
    cache_ttl_seconds: int = int(os.getenv("CACHE_TTL_SECONDS", "3600"))
    cache_enabled: bool = _bool("CACHE_ENABLED", "true")

    # --- guardrails ---
    blocked_topics: str = os.getenv(
        "BLOCKED_TOPICS", "weapons,social engineering,credit card fraud,how to make explosives"
    )


settings = Settings()
