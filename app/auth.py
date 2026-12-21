"""Team API keys. Keys are stored as sha256 hashes; the plaintext is shown once at creation."""
import hashlib
import secrets

from fastapi import Header, HTTPException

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


async def team_from_auth(authorization: str | None = Header(default=None)) -> Team:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail={"error": "missing_api_key", "message": "Send Authorization: Bearer <team key>."})
    key = authorization.split(" ", 1)[1].strip()
    row = await pool().fetchrow(
        """
        select k.id as key_id, k.label, t.id as team_id, t.name, t.rpm, t.budget_inr,
               t.monthly_tokens, t.blocked_topics, t.policy
        from api_keys k join teams t on t.id = k.team_id
        where k.key_hash = $1 and k.revoked = false
        """,
        hash_key(key),
    )
    if row is None:
        raise HTTPException(status_code=401, detail={"error": "invalid_api_key", "message": "Unknown or revoked key."})
    return Team(row)
