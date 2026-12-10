"""Weekly ``synthesize-rules`` job.

Reads ``System/decision-log.md``, finds consistent override patterns, and builds a
proposed new ``priority-rules.md`` plus a unified diff. Nothing is applied here:
the proposal is saved to local state and sent to Telegram; only an approval tap
(via the executor's ``apply_rule_diff``) writes it.

The changes themselves are computed deterministically. A local model may only
phrase the one-paragraph summary (``prompts/synthesize_rules.md``).
"""

from __future__ import annotations

import difflib
import re
import secrets
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from pydantic import ValidationError

from agents.schemas import SynthesisSummaryOutput, json_schema
from kanban_core.llm import LLMBackend, LLMError
from kanban_core.models import Tier, utcnow
from kanban_core.prompts import load_prompt
from kanban_core.state import RuleDiffProposal
from obsidian.decision_log import DecisionEntry
from obsidian.rules import Rule, RuleMatch, RulesSpec, parse_rules, render_rules, sha256_text

MIN_EVIDENCE = 3
MIN_SHARE = 0.6


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:48] or "rule"


def propose_changes(spec: RulesSpec, entries: list[DecisionEntry]) -> tuple[RulesSpec, list[str]]:
    """Return a modified copy of ``spec`` and a plain-language list of changes."""
    new = spec.model_copy(deep=True)
    changes: list[str] = []
    overrides = [e for e in entries if e.action == "override" and e.final_tier]

    by_rule: dict[str, list[Tier]] = defaultdict(list)
    by_domain: dict[str, list[Tier]] = defaultdict(list)
    for e in overrides:
        assert e.final_tier is not None
        if e.rule_id:
            by_rule[e.rule_id].append(e.final_tier)
        elif e.sender_domain:
            by_domain[e.sender_domain.lower()].append(e.final_tier)

    for rule_id, tiers in sorted(by_rule.items()):
        rule = new.get(rule_id)
        if rule is None or len(tiers) < MIN_EVIDENCE:
            continue
        tier, n = Counter(tiers).most_common(1)[0]
        if tier != rule.tier and n / len(tiers) >= MIN_SHARE:
            changes.append(
                f"Rule {rule_id}: change tier {rule.tier} -> {tier} ({n} of {len(tiers)} overrides)"
            )
            rule.tier = tier
            rule.calibration.streak = 0
            rule.calibration.mode = "calibrating"
            rule.calibration.graduated_at = None

    covered = {d.lower() for r in new.rules for d in r.match.sender_domains}
    for domain, tiers in sorted(by_domain.items()):
        if domain in covered or len(tiers) < MIN_EVIDENCE:
            continue
        tier, n = Counter(tiers).most_common(1)[0]
        if n / len(tiers) < MIN_SHARE:
            continue
        rid = "sender-" + _slug(domain)
        while new.get(rid) is not None:
            rid += "-x"
        new.rules.append(
            Rule(
                id=rid,
                description=f"Mail from {domain} (learned from {n} overrides)",
                tier=tier,
                priority=50,
                match=RuleMatch(sender_domains=[domain]),
            )
        )
        changes.append(f"New rule {rid}: {domain} -> {tier} ({n} of {len(tiers)} overrides)")
    return new, changes


def build_proposal(
    rules_text: str,
    entries: list[DecisionEntry],
    *,
    since: datetime | None = None,
    summarizer: LLMBackend | None = None,
) -> RuleDiffProposal | None:
    cutoff = since or (utcnow() - timedelta(days=7))
    recent = [e for e in entries if e.timestamp >= cutoff]
    spec = parse_rules(rules_text)
    new_spec, changes = propose_changes(spec, recent)
    if not changes:
        return None
    new_text = render_rules(rules_text, new_spec)
    diff = "".join(
        difflib.unified_diff(
            rules_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile="System/priority-rules.md",
            tofile="System/priority-rules.md (proposed)",
        )
    )
    summary = " ".join(changes)
    if summarizer is not None:
        if summarizer.kind != "local":
            raise PermissionError("rule synthesis may only use a local model")
        try:
            system, user = load_prompt("synthesize_rules").render(changes="\n".join(changes))
            out = SynthesisSummaryOutput.model_validate(
                summarizer.generate_json(system, user, json_schema(SynthesisSummaryOutput))
            )
            summary = out.summary
        except (LLMError, ValidationError):
            pass
    return RuleDiffProposal(
        proposal_id=secrets.token_hex(6),
        created_at=utcnow().isoformat(),
        base_sha256=sha256_text(rules_text),
        new_sha256=sha256_text(new_text),
        new_text=new_text,
        diff=diff,
        changes=changes,
        summary=summary,
    )
