"""Private local state under ``STATE_DIR`` (folder 0700, files 0600).

Holds pending proposals, staged drafts, rule-diff proposals, used action nonces,
processed item refs, the clinical-hold registry and the executor audit log. None of
this lives in the Obsidian vault.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from kanban_core.models import TriageProposal, utcnow


def ensure_private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def write_private_text(path: Path, text: str) -> None:
    ensure_private_dir(path.parent)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def write_private_json(path: Path, data: Any) -> None:
    write_private_text(path, json.dumps(data, indent=2, default=str))


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


# ---------- clinical registry (refs only) ----------


def clinical_refs(hold_dir: Path) -> frozenset[str]:
    return frozenset(read_json(hold_dir / "refs.json", []))


def register_clinical_ref(hold_dir: Path, ref: str) -> None:
    refs = set(read_json(hold_dir / "refs.json", []))
    refs.add(ref)
    write_private_json(hold_dir / "refs.json", sorted(refs))


# ---------- rule diff proposals ----------


class RuleDiffProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal_id: str
    created_at: str
    base_sha256: str
    new_sha256: str
    new_text: str
    diff: str
    changes: list[str]
    summary: str
    status: str = "pending"


class StateStore:
    def __init__(self, root: Path) -> None:
        self.root = ensure_private_dir(root)

    # paths
    @property
    def proposals_dir(self) -> Path:
        return ensure_private_dir(self.root / "proposals")

    @property
    def rule_proposals_dir(self) -> Path:
        return ensure_private_dir(self.root / "rule-proposals")

    @property
    def drafts_dir(self) -> Path:
        return ensure_private_dir(self.root / "drafts")

    @property
    def clinical_hold_dir(self) -> Path:
        return ensure_private_dir(self.root / "clinical-hold")

    # triage proposals
    def save_proposal(self, p: TriageProposal) -> None:
        write_private_text(
            self.proposals_dir / f"{p.proposal_id}.json", p.model_dump_json(indent=2)
        )

    def get_proposal(self, proposal_id: str) -> TriageProposal | None:
        if not proposal_id.isalnum():
            return None
        path = self.proposals_dir / f"{proposal_id}.json"
        if not path.exists():
            return None
        return TriageProposal.model_validate_json(path.read_text(encoding="utf-8"))

    def all_proposals(self) -> list[TriageProposal]:
        return [
            TriageProposal.model_validate_json(path.read_text(encoding="utf-8"))
            for path in sorted(self.proposals_dir.glob("*.json"))
        ]

    def pending_proposals(self) -> list[TriageProposal]:
        return [p for p in self.all_proposals() if p.status == "pending"]

    # rule diff proposals
    def save_rule_proposal(self, p: RuleDiffProposal) -> None:
        write_private_text(
            self.rule_proposals_dir / f"{p.proposal_id}.json", p.model_dump_json(indent=2)
        )

    def get_rule_proposal(self, proposal_id: str) -> RuleDiffProposal | None:
        if not proposal_id.isalnum():
            return None
        path = self.rule_proposals_dir / f"{proposal_id}.json"
        if not path.exists():
            return None
        return RuleDiffProposal.model_validate_json(path.read_text(encoding="utf-8"))

    # processed refs (dedupe across runs)
    def seen(self) -> set[str]:
        return set(read_json(self.root / "seen.json", []))

    def mark_seen(self, refs: set[str]) -> None:
        write_private_json(self.root / "seen.json", sorted(self.seen() | refs))

    # nonces (replay protection for signed actions)
    def use_nonce(self, nonce: str, expires_at: int) -> bool:
        """Record a nonce. False if it was already used (a replay)."""
        path = self.root / "nonces.json"
        now = int(time.time())
        data: dict[str, int] = {k: v for k, v in read_json(path, {}).items() if v >= now}
        if nonce in data:
            return False
        data[nonce] = expires_at
        write_private_json(path, data)
        return True

    # small key/value for the bot and synth
    def get_kv(self, key: str, default: Any = None) -> Any:
        return read_json(self.root / "kv.json", {}).get(key, default)

    def set_kv(self, key: str, value: Any) -> None:
        data = read_json(self.root / "kv.json", {})
        data[key] = value
        write_private_json(self.root / "kv.json", data)

    # audit (metadata only)
    def audit(self, **fields: Any) -> None:
        path = self.root / "executor-audit.jsonl"
        ensure_private_dir(path.parent)
        line = json.dumps({"at": utcnow().isoformat(), **fields}, default=str)
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
