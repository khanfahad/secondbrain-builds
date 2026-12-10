---
type: priority-rules
schema_version: 1
tags: [system, kanban-agents]
---

# Priority rules

These rules decide which Kanban lane a new item lands in: **urgent**, **high**,
**moderate** or **low**. Lower `priority` numbers are checked first; the first
rule that matches wins. Items no rule matches are tiered by the local model and
always wait for your tap.

Edit anything **outside** the fenced `kanban-rules` block freely; it's for you.
Inside the block, keep valid YAML. The `calibration` sections are maintained by
the system (streaks, agreement counts, graduation), so leave those alone unless
you mean to reset a rule.

How graduation works: every time you approve a rule's proposed tier its `streak`
goes up by one; any override resets it to zero. When `streak` reaches the
graduation threshold (`GRADUATION_THRESHOLD`, default 10) the rule's `mode`
becomes `autonomous` and its items are filed without waiting for a tap (drafts
still wait for you). One override sends the rule straight back to `calibrating`.

The weekly `synthesize-rules` job proposes changes to this block as a diff for
your approval in Telegram. Nothing here changes without that approval or your
own edit.

## Rules

```yaml kanban-rules
schema_version: 1
rules:
- id: deadline-today
  description: Mentions a deadline that is today or already past
  tier: urgent
  priority: 10
  match:
    subject_keywords: [due today, overdue, deadline today, final reminder, urgent]
  calibration:
    mode: calibrating
    streak: 0
    matches: 0
    agreements: 0
    overrides: 0
    graduated_at: null
- id: calendar-change
  description: Calendar invites, reschedules and cancellations
  tier: high
  priority: 20
  match:
    subject_keywords: [invitation, rescheduled, updated invitation, cancelled, canceled]
  calibration:
    mode: calibrating
    streak: 0
    matches: 0
    agreements: 0
    overrides: 0
    graduated_at: null
- id: newsletters
  description: Newsletters, digests and marketing mail
  tier: low
  priority: 90
  match:
    body_keywords: [unsubscribe, view in browser, manage preferences]
  calibration:
    mode: calibrating
    streak: 0
    matches: 0
    agreements: 0
    overrides: 0
    graduated_at: null
```
