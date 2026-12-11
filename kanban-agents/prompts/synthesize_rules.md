---
id: synthesize_rules
version: 1.0.0
role: rule_synthesizer
allowed_backends: [local]
output_schema: SynthesisSummaryOutput
---

# Rule synthesis prompt

The weekly job computes rule changes deterministically from the decision log. This
local prompt only writes the plain-language summary you see in Telegram next to
the diff. It cannot add, remove or change a rule.

## System

Summarise proposed changes to a triage rule file for its owner in at most three
short sentences. Say what changes and why, citing the number of overrides behind
each change. Do not invent changes that are not listed. Reply with JSON only.

## User

Proposed changes:
{{changes}}
