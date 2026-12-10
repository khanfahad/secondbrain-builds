"""Calibration engine: per-rule agreement streaks and graduation.

Deterministic (no model calls) so the executor may use it.

* ``CALIBRATION_MODE=1`` (default): every rule starts in ``calibrating``. Each
  approval of a rule's proposed tier adds one to its streak; an override resets
  the streak to zero. When the streak reaches ``GRADUATION_THRESHOLD`` the rule
  becomes ``autonomous``. An override of an autonomous rule demotes it at once.
* ``CALIBRATION_MODE=0``: kill switch. Every rule is treated as calibrating, so
  every item waits for a tap. Streaks are still counted but nothing graduates.
* Items no rule matches are always calibrating.
"""

from __future__ import annotations

from dataclasses import dataclass

from kanban_core.models import Mode, utcnow
from obsidian.rules import Rule, RuleCalibration, RulesSpec, RulesStore


@dataclass
class CalibrationEngine:
    rules: RulesStore
    threshold: int = 10
    enabled: bool = True

    def mode_for_rule(self, rule: Rule | None) -> Mode:
        if rule is None or not self.enabled:
            return "calibrating"
        cal = rule.calibration
        if cal.mode == "autonomous" and cal.streak >= self.threshold:
            return "autonomous"
        return "calibrating"

    def modes(self, spec: RulesSpec) -> dict[str, Mode]:
        return {r.id: self.mode_for_rule(r) for r in spec.rules}

    def record_agreement(self, rule_id: str | None) -> RuleCalibration | None:
        if rule_id is None:
            return None

        def mutate(spec: RulesSpec) -> RuleCalibration | None:
            rule = spec.get(rule_id)
            if rule is None:
                return None
            cal = rule.calibration
            cal.streak += 1
            cal.matches += 1
            cal.agreements += 1
            if self.enabled and cal.mode != "autonomous" and cal.streak >= self.threshold:
                cal.mode = "autonomous"
                cal.graduated_at = utcnow()
            return cal.model_copy()

        return self.rules.update(mutate)

    def record_override(self, rule_id: str | None) -> RuleCalibration | None:
        if rule_id is None:
            return None

        def mutate(spec: RulesSpec) -> RuleCalibration | None:
            rule = spec.get(rule_id)
            if rule is None:
                return None
            cal = rule.calibration
            cal.streak = 0
            cal.matches += 1
            cal.overrides += 1
            if cal.mode == "autonomous":
                cal.mode = "calibrating"
                cal.graduated_at = None
            return cal.model_copy()

        return self.rules.update(mutate)
