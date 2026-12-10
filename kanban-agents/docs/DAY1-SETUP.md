# Day 1: M6 Mac mini setup and calibration launch

One pass, top to bottom, in a logged-in GUI session on the Mac mini. Nothing here
needs `sudo` or Full Disk Access for `/bin/bash`. Everything is per-user.

## 1. Prerequisites (about 10 minutes)

- [ ] Python 3.11+ (`python3 --version`; Homebrew `python@3.12` is fine).
- [ ] Ollama running, with your triage model pulled: `ollama pull <model>`
      (optional: an embedding model for research cross-links).
- [ ] A **new, separate work bot** from @BotFather. Never reuse the family bot token.
- [ ] Your numeric Telegram user id (for example from @userinfobot).

## 2. Install

```bash
cd kanban-agents
./install.sh --no-load          # copies to ~/Library/Application Support/KanbanAgents
```

- [ ] Edit `~/Library/Application Support/KanbanAgents/.env` (mode 600). Fill in
      `VAULT_PATH`, `OLLAMA_MODEL`, `TELEGRAM_WORK_BOT_TOKEN`,
      `TELEGRAM_ALLOWED_USER_ID`, and `TELEGRAM_FAMILY_BOT_TOKEN` (only so the
      doctor can prove the two bots differ). `ACTION_SIGNING_KEY` is generated for you.
- [ ] Set `CLINICAL_KEYWORDS` and `CLINICAL_SENDER_DOMAINS` for your practice
      (clinic and EHR sender domains). The built-in PHI scanner is a floor, not a ceiling.
- [ ] Leave `ALLOW_CLOUD_ESCALATION=0` and `CLOUD_PROVIDER=none` for the first week.

## 3. Verify, then load

```bash
kanban-agent --doctor           # every line should be OK
kanban-agent --init-vault       # adds System/, People/_template.md, Kanban board (never overwrites)
kanban-agent --import-v1        # copies V1 files from V1_CONFIG_DIR, originals untouched
kanban-agent --dry-run          # triage the inbox; writes and sends nothing
./install.sh                    # re-run to render, plutil -lint and load the 3 LaunchAgents
launchctl print gui/$(id -u)/com.local.kanban-agents.triage | head
```

## 4. Start calibration

- [ ] `CALIBRATION_MODE=1` (default). Each hourly run proposes tier, rationale,
      next step and a draft, then waits for your tap in Telegram.
- [ ] Use **Approve**, **Tier U/H/M/L**, **Reject + Reason** and **View Draft**.
      Overrides ask for a quick reason (preset buttons or a typed reply) and are
      appended to `System/decision-log.md`.
- [ ] Sunday 18:00 the synthesize job sends a proposed diff to `System/priority-rules.md`.
      Nothing changes until you approve it.
- [ ] A rule graduates to autonomous filing after `GRADUATION_THRESHOLD` (10)
      un-overridden matches in a row. Setting `CALIBRATION_MODE=0` is **not**
      graduation: it is the kill switch that stops autonomous filing for every rule.

## 5. Things only the Mac can confirm (could not be tested in the Linux VM)

| Check | Why | How |
|---|---|---|
| `plutil -lint` and `launchctl bootstrap` | macOS-only tools; the VM only validated the plists with plistlib and xmllint | `install.sh` runs both; check `~/Library/Logs/KanbanAgents/` |
| Files & Folders prompt | If the vault is in `~/Documents`, macOS asks once to let the venv's python read it | Approve the prompt on the first `--doctor`; no bash Full Disk Access needed |
| Obsidian Kanban reload | Writes are atomic (temp file + rename, with a re-read before each write) but the plugin's refresh behaviour while the board is open was not observable here | Open the board, run `--run-once`, confirm the card shows and your manual edits remain |
| Apple Mail `.eml` drafts | Default adapter writes `X-Unsent: 1` drafts to `STATE_DIR/drafts`; whether Mail opens them as editable drafts depends on the macOS version | Open one with Mail; if it opens read-only, configure the macuse adapter |
| macuse command syntax | Not available in the VM, so adapters take argument templates instead of guessing | Fill `MACUSE_BIN` and `MACUSE_*_ARGS`, set `MAIL_DRAFT_ADAPTER=macuse`; any template containing "send" is refused |
| Real Ollama model output | Tests used a mocked Ollama and a loopback fake server | Watch the first few `--dry-run` proposals for sensible tiers |
| Telegram end to end | Tests used fake Telegram updates | Send `/start` from your account (you get the help text); a message from any other account must get no reply |

## 6. Privacy checks to repeat after any change

- [ ] Drop a synthetic item containing one of your `CLINICAL_KEYWORDS` into
      `INBOX_DIR`, run `--run-once`, and confirm: no Kanban card, Telegram shows only
      a reference id and tier, and the item sits in `STATE_DIR/clinical-hold` (0600).
- [ ] Before enabling cloud escalation, re-run `--doctor` and read the cloud
      lines. Only non-clinical `kanban_comms` prompts that pass the PHI scan can go out.
