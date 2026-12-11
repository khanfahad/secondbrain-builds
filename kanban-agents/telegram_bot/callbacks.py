"""Compact, MAC-protected Telegram ``callback_data`` (Telegram allows 64 bytes).

Format: ``op|proposal_id|arg|mac`` where mac is a truncated HMAC of the rest under
the action signing key. A forged or edited callback fails verification and is
ignored before anything else happens.
"""

from __future__ import annotations

import hmac
from dataclasses import dataclass

from executor.tokens import short_mac

OPS = frozenset({"ap", "ct", "rj", "vd", "rs", "ds", "rd", "rx"})


class BadCallback(ValueError):
    pass


@dataclass(frozen=True)
class Callback:
    op: str
    proposal_id: str
    arg: str


class CallbackCodec:
    def __init__(self, key: str) -> None:
        self._key = key

    def encode(self, op: str, proposal_id: str, arg: str = "") -> str:
        if op not in OPS or "|" in proposal_id + arg:
            raise BadCallback("bad callback parts")
        body = f"{op}|{proposal_id}|{arg}"
        data = f"{body}|{short_mac(self._key, body)}"
        if len(data.encode()) > 64:
            raise BadCallback("callback_data exceeds 64 bytes")
        return data

    def decode(self, data: str) -> Callback:
        parts = (data or "").split("|")
        if len(parts) != 4:
            raise BadCallback("malformed callback")
        op, pid, arg, mac = parts
        if op not in OPS:
            raise BadCallback("unknown op")
        if not hmac.compare_digest(mac, short_mac(self._key, f"{op}|{pid}|{arg}")):
            raise BadCallback("callback MAC mismatch")
        return Callback(op, pid, arg)
