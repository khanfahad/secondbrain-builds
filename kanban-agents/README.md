# kanban-agents

Self-learning 4-tier Obsidian Kanban triage for an always-on Mac mini, with
role-isolated agents, a clinical/PHI gatekeeper, and a Telegram approval bot that
drives a deterministic, non-AI executor. Start with
[docs/DAY1-SETUP.md](docs/DAY1-SETUP.md).

## Hard rules the code enforces

- **Clinical/PHI never leaves the machine.** A deterministic scanner runs first;
  the local Gatekeeper can add a clinical flag but never remove one; if the local
  model is down, items are deferred, not guessed. Clinical items are held in
  `STATE_DIR/clinical-hold` (0600) and never reach the cloud router, the vault or a
  Telegram message body. Telegram only sees a reference id and tier.
- **Drafts only.** There is no send path. The executor refuses `send_email` and
  `send_message` before any other check, and adapters have no `send` method.
- **Local first.** Ollama does triage, classification and indexing. Cloud
  (Claude/Gemini) is off by default and only `kanban_comms` may escalate, only for
  cleared non-clinical items whose final prompt passes a second PHI scan.
- **No secrets in the repo.** Everything comes from `.env` (see `.env.example`).

## Layout

| Path | What it does |
|---|---|
| `obsidian/` | Kanban parser/writer (byte-exact round trip, `urgent/high/moderate/low` lanes, atomic locked writes), priority rules, decision log, people notes, vault templates |
| `agents/` | `gatekeeper` (local only), `clinical_airgap` (zero-egress contract), `kanban_comms` (tier, next step, draft in your voice), `research_memory` (read-only Obsidian + Zotero links); Pydantic v2 schemas |
| `prompts/` | Versioned system prompts, editable without touching Python (`CHANGELOG.md`) |
| `calibration/` | Calibration mode, override reasons, per-rule streaks and graduation, weekly rule-diff synthesis |
| `telegram_bot/` | Work bot, allowlisted to one user id, metadata-only alerts with Approve / Tier U/H/M/L / Reject + Reason / View Draft |
| `executor/` | Deterministic runner: signed, expiring, single-use action tokens; allowlist `move_kanban_card`, `create_mail_draft_stub`, `log_override`, `apply_rule_diff`; macuse adapter stubs |
| `kanban_core/` | Settings, PHI scanner, escalation router, egress guard, state store, intake, CLI, doctor |
| `launchd/`, `install.sh`, `uninstall.sh` | Per-user LaunchAgents: hourly triage, the bot listener, weekly synthesis |
| `scripts/import_v1_configs.py` | Imports `voice-profile.md`, `triage-rules.md`, `response-patterns.md`, `CLAUDE.md` read-only from `V1_CONFIG_DIR` (default `~/Documents/AI Workflow`) |
| `tests/` | 127 pytest unit and end-to-end tests with mocked Ollama, cloud, vault and Telegram; `run_checks.sh` writes `TEST-OUTPUT.txt` |

## CLI

```text
kanban-agent --doctor | --init-vault | --dry-run | --run-once
             --synthesize-rules | --import-v1 [--source DIR] [--force] | --bot
```

## Development

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
tests/run_checks.sh        # ruff, ruff format, mypy --strict, pytest, plist/XML, bash -n
```

All test data is synthetic.
