"""Signed action tokens (HMAC-SHA256 over canonical JSON).

Only code that holds ``ACTION_SIGNING_KEY`` (the Telegram bot after an authorised
tap, and the pipeline for graduated-rule filing) can mint a token the executor will
run. Model output can't: it never sees the key, and the executor ignores anything
unsigned.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

MIN_KEY_BYTES = 32


class ActionToken(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    action: str = Field(min_length=1, max_length=64)
    params: dict[str, Any]
    proposal_id: str = Field(min_length=1, max_length=64)
    nonce: str = Field(min_length=16, max_length=64)
    issued_at: int
    expires_at: int
    signature: str = ""


def _key_bytes(key: str) -> bytes:
    raw = key.encode("utf-8")
    if len(raw) < MIN_KEY_BYTES:
        raise ValueError("ACTION_SIGNING_KEY must be at least 32 characters")
    return raw


def canonical(token: ActionToken) -> bytes:
    body = token.model_dump(exclude={"signature"})
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def compute_signature(key: str, token: ActionToken) -> str:
    return hmac.new(_key_bytes(key), canonical(token), hashlib.sha256).hexdigest()


def sign_action(
    key: str,
    action: str,
    params: dict[str, Any],
    proposal_id: str,
    *,
    ttl_s: int = 3600,
    now: int | None = None,
) -> ActionToken:
    issued = int(time.time()) if now is None else now
    unsigned = ActionToken(
        action=action,
        params=params,
        proposal_id=proposal_id,
        nonce=secrets.token_hex(16),
        issued_at=issued,
        expires_at=issued + ttl_s,
    )
    return unsigned.model_copy(update={"signature": compute_signature(key, unsigned)})


def verify_signature(key: str, token: ActionToken) -> bool:
    if not token.signature:
        return False
    return hmac.compare_digest(token.signature, compute_signature(key, token))


def short_mac(key: str, message: str, length: int = 12) -> str:
    """Truncated MAC for Telegram callback_data (64-byte limit)."""
    return hmac.new(_key_bytes(key), message.encode(), hashlib.sha256).hexdigest()[:length]
