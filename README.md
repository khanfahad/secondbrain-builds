# secondbrain-builds

Deployment bundles for the always-on M6 Mac mini second brain. Each folder installs on its own and has its own Day-1 setup doc.

| Build | What it is | Day-1 setup |
|---|---|---|
| [`secondbrain-voice/`](secondbrain-voice/) | Voice-to-Obsidian pipeline: C19 recorder → KhanServer SMB → MacWhisper Pro (WhisperKit / Qwen3-ASR, whisper.cpp fallback) → local Ollama → Obsidian Voice Log + UGOS Uliya KB, with a clinical/PHI exclusion guard. [README](secondbrain-voice/README.md) | [DAY1-CHECKLIST.md](secondbrain-voice/docs/DAY1-CHECKLIST.md) |
| [`kanban-agents/`](kanban-agents/) | Self-learning 4-tier Obsidian Kanban triage: local Ollama gatekeeper with a hard clinical/PHI block, role-isolated agents, calibration with per-rule graduation, and a Telegram Work Bot driving a deterministic drafts-only executor. [README](kanban-agents/README.md) | [DAY1-SETUP.md](kanban-agents/docs/DAY1-SETUP.md) |
| [`research-scanners/`](research-scanners/) | HBKU grant finder and monthly top-20 psychology journal CFP scanner: polite scrapers + Grants.gov API → SQLite dedupe → local Ollama fit score → Obsidian digests, Telegram cards and Kanban handoffs. [README](research-scanners/README.md) | [DAY1-SETUP.md](research-scanners/docs/DAY1-SETUP.md) |
| `family-dashboard/` | *Placeholder.* Not in this repo yet; to be added locally. | — |

## Unified M6 Mac mini deployment order

1. **Base:** macOS updates, Homebrew, Python 3, Ollama with the models each bundle's README lists, and the Obsidian vault in place.
2. **`secondbrain-voice/`** first: it sets up the shared vault paths, the KhanServer SMB mount and the clinical/PHI guard the other bundles assume.
3. **`kanban-agents/`** next: it owns the Kanban boards and the Telegram Work Bot / executor.
4. **`research-scanners/`** last: its digests and cards hand off into the Kanban boards from step 3.
5. Run each bundle's Day-1 doc to the end, including the macOS-only checks (`plutil -lint` on the LaunchAgents, `launchctl` load/list).

### Telegram bots

Create a **separate BotFather token** for each bot. Only one process can poll a token at a time.

- **Family:** `TELEGRAM_FAMILY_BOT_TOKEN` (family side; also used by `family-dashboard/` once added).
- **Work / Kanban:** `TELEGRAM_WORK_BOT_TOKEN` in `kanban-agents/.env`.
- **Research:** its own `TELEGRAM_BOT_TOKEN` in `research-scanners/.env`, **or** install with `./install.sh --no-bot` to skip its bot and keep the scheduled digests and cards.

Secrets live only in each bundle's local `.env` (copied from `.env.example`). Never commit them.
