"""Provider adapters.

Both providers speak the OpenAI wire format, so one adapter class covers them.
The differences that matter are the base URL, the model name and the price.
"""
from dataclasses import dataclass

from ..config import settings


@dataclass(frozen=True)
class Provider:
    name: str
    base_url: str
    api_key: str
    model: str
    # USD per 1M tokens
    price_in_usd: float
    price_out_usd: float
    # Higher is better; used by the "quality" routing policy.
    quality_rank: int
    # Typical time to first useful byte, milliseconds, used by the "fastest"
    # routing policy. A static config number, not a live measurement; every trace
    # records the real latency so the two can be compared.
    latency_ms: int = 1500

    @property
    def chat_url(self) -> str:
        return self.base_url.rstrip("/") + "/chat/completions"

    def cost_inr(self, prompt_tokens: int, completion_tokens: int) -> float:
        usd = (prompt_tokens / 1_000_000) * self.price_in_usd + (
            completion_tokens / 1_000_000
        ) * self.price_out_usd
        return round(usd * settings.usd_to_inr, 6)


def _build() -> dict[str, Provider]:
    out: dict[str, Provider] = {}
    if settings.groq_api_key:
        out["groq"] = Provider(
            name="groq",
            base_url=settings.groq_base_url,
            api_key=settings.groq_api_key,
            model=settings.groq_model,
            price_in_usd=settings.price_usd_per_1m["groq"]["in"],
            price_out_usd=settings.price_usd_per_1m["groq"]["out"],
            quality_rank=2,
            latency_ms=400,
        )
    if settings.gemini_api_key:
        out["gemini"] = Provider(
            name="gemini",
            base_url=settings.gemini_base_url,
            api_key=settings.gemini_api_key,
            model=settings.gemini_model,
            price_in_usd=settings.price_usd_per_1m["gemini"]["in"],
            price_out_usd=settings.price_usd_per_1m["gemini"]["out"],
            quality_rank=1,
            latency_ms=1400,
        )
    return out


PROVIDERS: dict[str, Provider] = _build()


def provider_names() -> list[str]:
    return sorted(PROVIDERS)


def by_model_name(model: str) -> Provider | None:
    """A caller may name a concrete model instead of a route."""
    for p in PROVIDERS.values():
        if p.model == model:
            return p
    return None
