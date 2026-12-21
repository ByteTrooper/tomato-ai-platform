"""Route selection: which provider order to try for a team."""
from ..config import settings
from .providers import PROVIDERS, Provider, by_model_name

QUALITY_ORDER = ["gemini", "groq"]


def order_for(team_policy: str, requested_model: str, chaos_failing: set[str]) -> list[Provider]:
    """Returns the provider attempt order.

    A caller that names a concrete model pins that provider first, then falls back
    through the normal policy order so a pinned model still survives an outage.
    """
    available = [p for p in PROVIDERS.values() if p.name not in chaos_failing]
    if not available:
        # everything is marked failing by the chaos header: still try, better to
        # attempt than to refuse, and the trace records that we were told to fail.
        available = list(PROVIDERS.values())

    pinned = by_model_name(requested_model)
    if team_policy == "cheapest":
        ordered = sorted(available, key=lambda p: p.price_out_usd)
    elif team_policy == "fastest":
        # Latency first, price only as a tie break. This used to sort by price,
        # which made "fastest" an alias for "cheapest" and was wrong in exactly
        # the case the policy exists for.
        ordered = sorted(available, key=lambda p: (p.latency_ms, p.price_out_usd, p.name))
    elif team_policy == "quality":
        ordered = sorted(available, key=lambda p: -p.quality_rank)
    else:
        ordered = sorted(available, key=lambda p: p.price_out_usd)

    if pinned is not None:
        ordered = [pinned] + [p for p in ordered if p.name != pinned.name]
    return ordered


def policy_names() -> list[str]:
    return ["cheapest", "fastest", "quality"]
