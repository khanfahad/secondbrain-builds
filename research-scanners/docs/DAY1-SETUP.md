# Day-1 Mac mini setup: Research Scanners

About 30 minutes. Do the steps in order and tick each one off.

**1. Base system**
- [ ] System Settings › General › Date & Time: time zone **Doha, Qatar**. launchd starts jobs on the Mac's local clock, so this is what makes "1st of the month, 09:00" mean Doha time.
- [ ] System Settings › Energy: **Prevent automatic sleeping** on, **Start up automatically after a power failure** on. The jobs are LaunchAgents and run only while you're logged in to the desktop.
- [ ] `brew install python@3.12` (check: `python3.12 --version`).
- [ ] Ollama is running (menu bar) and has the summarizer model: `ollama list | grep secondbrain-summarizer`. If you haven't installed secondbrain-voice yet, either build it from `secondbrain-voice/ollama/Modelfile` (`ollama create secondbrain-summarizer -f Modelfile`) or set `RS_OLLAMA_MODEL=qwen3:14b` in `.env`. Without Ollama the scans still run with keyword scoring.

**2. Telegram Work Bot**
- [ ] In @BotFather, copy your Work Bot's token. Message @userinfobot to get your numeric user id.
- [ ] Only one program can poll a bot token at a time. If something else already polls the Work Bot, install with `--no-bot` (you still get the scheduled digests and cards; buttons need the bot running) or create a second bot just for research.

**3. Install**
- [ ] `git clone` the repo, `git checkout claude/research-scanners`, `cd research-scanners`.
- [ ] Optional check on the Mac itself: `python3.12 -m venv .venv && .venv/bin/pip install -e '.[dev]' && bash tests/run_checks.sh`. Expect **ALL CHECKS PASSED** (no internet needed).
- [ ] `./install.sh` (add `--with-weekly-grants` for a Sunday 08:30 grant digest). It creates `~/Library/Application Support/ResearchScanners/.env` (permissions 600).
- [ ] `open -e ~/Library/Application\ Support/ResearchScanners/.env`, fill in `TELEGRAM_BOT_TOKEN` and `TELEGRAM_ALLOWED_USER_ID`, save, then run `./install.sh` again so the bot LaunchAgent loads.
- [ ] When macOS asks whether Python may access **Documents** (the Obsidian vault), click **Allow**. No Full Disk Access for `/bin/bash` is needed.

**4. Doctor, run from Qatar** (this is the first real test of every URL)
- [ ] `RS=~/Library/Application\ Support/ResearchScanners; "$RS/.venv/bin/python" "$RS/cli.py" --home "$RS" --doctor`
- [ ] No `[FAIL]` lines. Every `NEEDS CHECK` line is a source the Mac couldn't read. Open that URL in Safari: if the page moved, put the new address in `config/grant_sources.yaml` or `config/journals.yaml`; if the publisher blocks automated access (common for Wiley, Elsevier, T&F), leave it, and the digest footer keeps flagging it so you can check it by hand.
- [ ] Journals marked `verified: "no"` in `journals.yaml` were guessed from each publisher's URL pattern because those sites refused the build machine. Confirm each one here.

**5. Add the HBKU SRO and Qatar Foundation pages**
- [ ] In `config/grant_sources.yaml`, find `hbku_sro_template`: paste the SRO funding-opportunities page you use (from your HBKU login or the SRO newsletter), keep `type: html_list` (or `html_page` for a single call page), and set `enabled: true`. Copy the block for more pages.
- [ ] Do the same for `qatar_foundation_research` if you have a QF funding page.
- [ ] Run `--doctor` again; the new sources should say `reachable`.

**6. Smoke tests (about 5 min)**
- [ ] `"$RS/.venv/bin/python" "$RS/cli.py" --home "$RS" --dry-run grants` prints a digest and writes nothing.
- [ ] In Telegram, send the bot `/grants family therapy`, then `/cfps`. Check that `Research/Grants/` and `Research/CFPs/` in the vault have new notes.
- [ ] Press **Add to Kanban (High)** on one card: a `rs-<id>.json` and `.md` pair appears in `SecondBrain/kanban-agents/inbox/`. Press **Bookmark** on another: it's added to `Research/Bookmarks.md`.
- [ ] `launchctl print gui/$(id -u)/com.khanfahad.research-scanner.cfps | grep -i state` shows the monthly job is loaded. Logs: `~/Library/Logs/ResearchScanners/`.
