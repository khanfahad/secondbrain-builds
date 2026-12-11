"""Clinical airgap: the only code path that handles a clinical item after the Gatekeeper.

Zero-network-egress contract (enforced, not just documented):

* ``preflight()`` refuses to run if any cloud client is wired to this agent, if its
  model is not a local backend, if the Ollama URL is not loopback, or if any
  clinical egress flag (``CLINICAL_ALLOW_NETWORK``, ``CLINICAL_ALLOW_CLOUD``,
  ``CLINICAL_AIRGAP_EGRESS``) is on.
* All work happens inside ``no_egress()``, which blocks non-loopback sockets for
  the whole process.
* Output goes only to ``<STATE_DIR>/clinical-hold/`` (folder 0700, files 0600).
  Never to Obsidian, never to Telegram, never to the router.
* The only thing returned for alerting is a ``ClinicalAlert``: an opaque ref and an
  optional tier. No sender, no subject, no body.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from agents.schemas import AirgapLLMOutput, GatekeeperVerdict, json_schema
from kanban_core.egress import no_egress
from kanban_core.llm import LLMBackend, LLMError, OllamaClient
from kanban_core.models import ClinicalAlert, ClinicalHoldRecord, InboxItem
from kanban_core.prompts import Prompt, load_prompt
from kanban_core.roles import require_backend, require_tool
from kanban_core.state import register_clinical_ref

ROLE: Final = "clinical_airgap"


class AirgapViolation(RuntimeError):
    pass


@dataclass
class ClinicalAirgap:
    hold_dir: Path
    llm: LLMBackend | None = None
    enabled_egress_flags: Sequence[str] = ()
    cloud_clients: Sequence[object] = ()
    prompt: Prompt | None = field(default=None)

    def preflight(self) -> None:
        if self.cloud_clients:
            raise AirgapViolation("a cloud client is wired to the clinical airgap")
        if self.enabled_egress_flags:
            raise AirgapViolation(
                "clinical egress flag(s) enabled: " + ", ".join(sorted(self.enabled_egress_flags))
            )
        if self.llm is not None:
            if self.llm.kind != "local":
                raise AirgapViolation("the clinical airgap may only use a local model")
            if isinstance(self.llm, OllamaClient) and not self.llm.is_loopback:
                raise AirgapViolation("OLLAMA_URL must be a loopback address for clinical work")
        require_backend(ROLE, "local")

    def _ensure_dir(self) -> None:
        self.hold_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.hold_dir, 0o700)

    def hold(
        self, item: InboxItem, verdict: GatekeeperVerdict
    ) -> tuple[ClinicalHoldRecord, ClinicalAlert]:
        if not verdict.clinical or verdict.ref != item.ref:
            raise AirgapViolation("only items the Gatekeeper marked clinical belong here")
        self.preflight()
        require_tool(ROLE, "write_clinical_hold")
        with no_egress():
            tier = None
            next_step = None
            if self.llm is not None:
                if self.prompt is None:
                    self.prompt = load_prompt("clinical_airgap")
                system, user = self.prompt.render(
                    source=item.source, subject=item.subject, body=item.body[:12_000]
                )
                try:
                    out = AirgapLLMOutput.model_validate(
                        self.llm.generate_json(system, user, json_schema(AirgapLLMOutput))
                    )
                    tier, next_step = out.tier, out.next_step
                except (LLMError, ValidationError):
                    tier, next_step = None, None
            record = ClinicalHoldRecord(
                ref=item.ref,
                source=item.source,
                item_id=item.item_id,
                received_at=item.received_at,
                reasons=list(verdict.reasons),
                proposed_tier=tier,
                proposed_next_step=next_step,
            )
            self._write(record)
        return record, ClinicalAlert(ref=item.ref, proposed_tier=tier)

    def _write(self, record: ClinicalHoldRecord) -> None:
        self._ensure_dir()
        path = self.hold_dir / f"{record.ref}.json"
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(record.model_dump_json(indent=2))
        os.chmod(path, 0o600)
        register_clinical_ref(self.hold_dir, record.ref)
