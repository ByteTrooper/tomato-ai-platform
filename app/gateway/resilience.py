"""Retries, backoff and a per-provider circuit breaker.

The breaker is per process. With more than one gateway instance each instance
learns provider health on its own; that is a deliberate single-node trade-off and
it is written up in ARCHITECTURE.md.
"""
import asyncio
import time
from dataclasses import dataclass, field

from ..config import settings

RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}


def is_retryable_status(status: int) -> bool:
    return status in RETRYABLE_STATUS


@dataclass
class CircuitBreaker:
    fail_threshold: int = settings.circuit_fail_threshold
    open_seconds: float = settings.circuit_open_seconds
    failures: int = 0
    opened_at: float | None = None
    half_open: bool = False

    @property
    def state(self) -> str:
        if self.opened_at is None:
            return "closed"
        if time.monotonic() - self.opened_at >= self.open_seconds:
            return "half_open"
        return "open"

    def allow(self) -> bool:
        s = self.state
        if s == "closed":
            return True
        if s == "half_open":
            # one probe at a time
            if self.half_open:
                return False
            self.half_open = True
            return True
        return False

    def record_success(self) -> None:
        self.failures = 0
        self.opened_at = None
        self.half_open = False

    def record_failure(self) -> None:
        self.failures += 1
        self.half_open = False
        if self.failures >= self.fail_threshold:
            self.opened_at = time.monotonic()


BREAKERS: dict[str, CircuitBreaker] = {}


def breaker(name: str) -> CircuitBreaker:
    if name not in BREAKERS:
        BREAKERS[name] = CircuitBreaker()
    return BREAKERS[name]


def breaker_snapshot() -> dict:
    return {
        name: {"state": b.state, "failures": b.failures}
        for name, b in BREAKERS.items()
    }


async def backoff(attempt: int) -> None:
    await asyncio.sleep(settings.backoff_base_s * (2 ** max(0, attempt - 1)))
