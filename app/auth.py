"""Team API keys. Keys are stored as sha256 hashes; the plaintext is shown once at creation."""
import hashlib
import secrets

from fastapi import Header, HTTPException, Request

from .db import pool


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def new_key() -> tuple[str, str, str]:
    """Returns (plaintext, hash, prefix)."""
    raw = "tmt_" + secrets.token_urlsafe(32)
    return raw, hash_key(raw), raw[:12]


class Team:
    def __init__(self, row):
        self.id = row["team_id"]
        self.name = row["name"]
        self.rpm = row["rpm"]
        self.budget_inr = float(row["budget_inr"])
        self.monthly_tokens = row["monthly_tokens"]
        self.blocked_topics = list(row["blocked_topics"] or [])
        self.policy = row["policy"]
        self.key_id = row["key_id"]
        self.key_label = row["label"]
        # Month-to-date spend comes back with the key lookup, so the budget check
        # does not need a round trip of its own.
        self.month_tokens = row["month_tokens"]
        self.month_inr = row["month_inr"]
        # Filled in as the request moves, so the trace can show where the time went.
        self.timings = {}


async def team_from_auth(request: Request, authorization: str | None = Header(default=None)) -> Team:
    import time as _time
    _t0 = _time.perf_counter()
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail={"error": "missing_api_key", "message": "Send Authorization: Bearer <team key>."})
    key = authorization.split(" ", 1)[1].strip()
    row = await pool().fetchrow(
        """
        select k.id as key_id, k.label, t.id as team_id, t.name, t.rpm, t.budget_inr,
               t.monthly_tokens, t.blocked_topics, t.policy,
               (select coalesce(sum(s.prompt_tokens + s.completion_tokens), 0)
                  from spend_ledger s
                 where s.team_id = t.id and s.created_at >= date_trunc('month', now())) as month_tokens,
               (select coalesce(sum(s.cost_inr), 0)
                  from spend_ledger s
                 where s.team_id = t.id and s.created_at >= date_trunc('month', now())) as month_inr
        from api_keys k join teams t on t.id = k.team_id
        where k.key_hash = $1 and k.revoked = false
        """,
        hash_key(key),
    )
    if row is None:
        raise HTTPException(status_code=401, detail={"error": "invalid_api_key", "message": "Unknown or revoked key."})
    team = Team(row)
    team.timings["auth"] = int((_time.perf_counter() - _t0) * 1000)
    return team
