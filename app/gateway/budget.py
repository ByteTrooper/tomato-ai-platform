"""Budgets and rate limits.

Requests per minute is an in-process sliding window per API key. Token and rupee
budgets are read from the spend ledger so they survive a restart.
"""
import time
from collections import defaultdict, deque

from ..db import pool

_WINDOWS: dict[str, deque] = defaultdict(deque)


def _hit_rpm(key_id: str, rpm: int) -> tuple[bool, int]:
    now = time.monotonic()
    window = _WINDOWS[key_id]
    while window and now - window[0] > 60:
        window.popleft()
    if len(window) >= rpm:
        return False, max(0, int(60 - (now - window[0])))
    window.append(now)
    return True, 0


async def check(team, key_id: str) -> tuple[bool, dict]:
    ok, retry_after = _hit_rpm(key_id, team.rpm)
    if not ok:
        return False, {
            "error": "rate_limit_exceeded",
            "message": f"Team limit of {team.rpm} requests per minute reached.",
            "retry_after_seconds": retry_after,
        }

    # Month-to-date totals arrive with the key lookup in auth, so this is not a
    # second round trip. A Team built without them asks the database instead.
    if getattr(team, "month_tokens", None) is not None:
        tokens = int(team.month_tokens)
        spent = float(team.month_inr or 0)
    else:
        row = await pool().fetchrow(
            """
            select coalesce(sum(prompt_tokens + completion_tokens), 0) as tokens,
                   coalesce(sum(cost_inr), 0) as inr
            from spend_ledger
            where team_id = $1 and created_at >= date_trunc('month', now())
            """,
            team.id,
        )
        tokens = int(row["tokens"])
        spent = float(row["inr"])
    if tokens >= team.monthly_tokens:
        return False, {
            "error": "token_budget_exceeded",
            "message": f"Monthly token budget of {team.monthly_tokens} used up.",
            "used_tokens": tokens,
        }
    if spent >= team.budget_inr:
        return False, {
            "error": "budget_exceeded",
            "message": f"Monthly budget of INR {team.budget_inr:.2f} used up.",
            "spent_inr": round(spent, 4),
        }
    return True, {"tokens_used": tokens, "spent_inr": round(spent, 4)}


async def record_spend(team_id, key_id, request_id, provider, model, pt, ct, cost, estimated, cache_hit=False):
    await pool().execute(
        """
        insert into spend_ledger
          (team_id, key_id, request_id, provider, model, prompt_tokens, completion_tokens,
           cost_inr, usage_estimated, cache_hit)
        values ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
        """,
        team_id, key_id, request_id, provider, model, pt, ct, cost, estimated, cache_hit,
    )
