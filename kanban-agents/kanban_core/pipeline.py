"""One triage pass: intake -> Gatekeeper -> (airgap | comms + research) -> calibration
-> proposal + Telegram alert, or graduated-rule auto-filing via the executor.

Clinical items stop at the airgap. The only thing that leaves that branch is a
``ClinicalAlert`` (opaque ref + optional tier).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from agents.clinical_airgap import ClinicalAirgap
from agents.gatekeeper import Gatekeeper, GatekeeperUnavailable
from agents.kanban_comms import KanbanComms, TriageFailed
from agents.research_memory import ResearchMemory
from calibration.engine import CalibrationEngine
from executor.runner import Executor, ExecutorRejection
from executor.tokens import sign_action
from kanban_core.intake import IntakeSource
from kanban_core.phi import PHIBlocked, PHIScanner
from kanban_core.state import StateStore
from obsidian.rules import RulesStore
from telegram_bot.client import TelegramError
from telegram_bot.notifier import Notifier

log = logging.getLogger("kanban_agents.pipeline")


@dataclass
class RunSummary:
    seen: int = 0
    skipped_duplicate: int = 0
    clinical_held: int = 0
    proposed: int = 0
    auto_filed: int = 0
    deferred: int = 0
    failed: int = 0
    alerts_sent: int = 0
    dry_run: bool = False
    lines: list[str] = field(default_factory=list)

    def render(self) -> str:
        head = (
            f"seen={self.seen} duplicate={self.skipped_duplicate} "
            f"clinical_held={self.clinical_held} "
            f"proposed={self.proposed} auto_filed={self.auto_filed} deferred={self.deferred} "
            f"failed={self.failed} alerts={self.alerts_sent} dry_run={self.dry_run}"
        )
        return "\n".join([head, *self.lines])


@dataclass
class Pipeline:
    source: IntakeSource
    gatekeeper: Gatekeeper
    airgap: ClinicalAirgap
    comms: KanbanComms
    research: ResearchMemory
    calibration: CalibrationEngine
    rules: RulesStore
    executor: Executor
    state: StateStore
    scanner: PHIScanner
    notifier: Notifier | None
    signing_key: str

    def run_once(self, *, dry_run: bool = False) -> RunSummary:
        summary = RunSummary(dry_run=dry_run)
        seen = self.state.seen()
        newly_seen: set[str] = set()
        for item in self.source.fetch():
            summary.seen += 1
            if item.ref in seen:
                summary.skipped_duplicate += 1
                continue
            try:
                verdict = self.gatekeeper.assess(item)
            except GatekeeperUnavailable:
                summary.deferred += 1
                summary.lines.append(f"{item.ref}: deferred (local model unavailable)")
                continue

            if verdict.clinical:
                summary.clinical_held += 1
                summary.lines.append(f"{item.ref}: clinical, held locally")
                if dry_run:
                    continue
                _, alert = self.airgap.hold(item, verdict)
                self.source.done(item, clinical=True)
                newly_seen.add(item.ref)
                if self.notifier is not None:
                    try:
                        self.notifier.clinical(alert)
                        summary.alerts_sent += 1
                    except (TelegramError, PHIBlocked):
                        log.warning("clinical alert not sent for %s", item.ref)
                continue

            cleared = self.gatekeeper.clear(item, verdict)
            spec = self.rules.read()
            rule = spec.match(cleared)
            links = self.research.link(cleared)
            try:
                proposal = self.comms.triage(
                    cleared,
                    spec,
                    mode_for=self.calibration.modes(spec),
                    related=links.as_wikilinks(),
                )
            except TriageFailed:
                summary.deferred += 1
                summary.lines.append(f"{item.ref}: deferred (triage model failed)")
                continue
            if self.scanner.scan_text(f"{proposal.next_step} {proposal.rationale}"):
                proposal.next_step = "Review this item."
                proposal.rationale = "(withheld by the privacy filter)"
            summary.lines.append(
                f"{item.ref}: {proposal.tier} via {proposal.backend}"
                f" rule={rule.id if rule else '-'} mode={proposal.mode}"
            )
            if dry_run:
                summary.proposed += 1
                continue

            self.state.save_proposal(proposal)
            if proposal.mode == "autonomous":
                try:
                    token = sign_action(
                        self.signing_key,
                        "move_kanban_card",
                        {
                            "proposal_id": proposal.proposal_id,
                            "tier": proposal.tier,
                            "origin": "autonomous",
                        },
                        proposal.proposal_id,
                        ttl_s=300,
                    )
                    self.executor.execute(token)
                    summary.auto_filed += 1
                    proposal = self.state.get_proposal(proposal.proposal_id) or proposal
                except ExecutorRejection as exc:
                    summary.lines.append(
                        f"{item.ref}: auto-file refused ({exc.code}); waiting for tap"
                    )
                    proposal.mode = "calibrating"
                    self.state.save_proposal(proposal)
                    summary.proposed += 1
            else:
                summary.proposed += 1
            self.source.done(item, clinical=False)
            newly_seen.add(item.ref)
            if self.notifier is not None:
                try:
                    self.notifier.proposal(proposal)
                    summary.alerts_sent += 1
                except TelegramError:
                    log.warning("alert not sent for %s; it stays pending", item.ref)
        if not dry_run and newly_seen:
            self.state.mark_seen(newly_seen)
        return summary
