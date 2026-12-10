# research-scanners

Two Telegram-triggered research automations for an HBKU psychology faculty member,
running on an always-on Mac mini (macOS, Python 3.12, local Ollama, Doha time):

1. **Grant finder**: `/grants` or `/grants <topic>` in the Work Bot (plus an optional
   Sunday 08:30 digest). Checks QRDI/QNRF, HBKU, QFI, Grants.gov (international-eligible
   filter), Templeton, Spencer, APA, Wellcome and any HBKU SRO pages you add.
2. **Journal CFP scanner**: on the 1st of every month at 09:00 Doha (and `/cfps`).
   Checks calls for papers and special issues for 20 psychology journals across APA,
   Taylor & Francis, Springer, Wiley, SAGE and Elsevier.

Each run writes an Obsidian note with YAML frontmatter and sends Telegram cards with
**Add to Kanban (High)**, **Add to Kanban (Moderate)**, **Bookmark** and **Dismiss**.

Start with [docs/DAY1-SETUP.md](docs/DAY1-SETUP.md).

## How it stays honest

- Every record carries scraper-verified fields only: `title`, `source_name`,
  `verified_url`, `deadline_raw`, `scraped_at_utc` (plus `eligibility_raw`). They live
  in a frozen dataclass (`core/models.py`) that nothing after the scraper can change.
- Ollama gets the fetched page text and may return only `{"fit_score": 1-5, "summary": "..."}`.
  Any other key is dropped, the score is clamped, and URLs, dates and money amounts are
  scrubbed out of the summary (`core/scoring.py`). Model output is never merged into a record.
- No date next to a deadline word, or no eligibility sentence, means the field says
  **Verify on source page**. Month-only phrases ("May 2027") are not treated as deadlines.
- Expired items are dropped. If Ollama is offline or replies badly, a transparent keyword
  scorer is used and the digest says so.

## Behaviour

| | |
|---|---|
| Dedupe | SQLite `state/scanners.db`. An item is **New** once, **Closing Soon** once when it enters the 30-day window, then silent. **Dismiss** hides it for good. |
| Politeness | One request per host every 3 s, 25 s timeout, 2 retries on 5xx, robots.txt respected, identifying User-Agent. |
| Broken sources | 403, 429, 404, robots refusal, malformed HTML or a changed page layout is logged in SQLite and listed under **Sources Needing Check** in the digest and the Telegram summary. A run never stops for one bad source. |
| Security | No secrets in the repo: `.env` (from `.env.example`, mode 600) holds the bot token and the one allowlisted Telegram user id. Anyone else is ignored; their button presses get "Not authorised". |
| Scheduling | launchd LaunchAgents limited to the logged-in GUI session (`Aqua`), running the bundle's own venv Python, so `/bin/bash` needs no Full Disk Access. |

## Layout

| Path | What it is |
|---|---|
| `config/research_profile.yaml` | Themes and keywords (Islamic psychology/TIIP, clinical & counseling, MFT, psychometrics, higher ed in Qatar/MENA), eligibility hints, exclusions. |
| `config/grant_sources.yaml` | Funders: JSON API, RSS, single page, list and table scrapers. `verified:` says how each URL was checked. HBKU SRO, Qatar Foundation and RSS entries are disabled templates. |
| `config/journals.yaml` | The 20 journals, each with its publisher adapter and CFP URL. |
| `config/settings.yaml` | Paths (Obsidian vault, Kanban inbox), HTTP, Ollama, digest settings. `RS_*` env vars override. |
| `scanners/` | `grants.py`, `cfps.py` (per-publisher adapters + generic fallback), `common.py` (pipeline). |
| `outputs/` | `obsidian.py` (digests, bookmarks), `telegram.py` (cards, bot), `kanban.py` ([handoff format](docs/KANBAN-HANDOFF.md)). |
| `cli.py` | `research-scanner --doctor`, `--dry-run`, `grants [--topic]`, `cfps`, `serve-bot`, `status`. |
| `launchd/` | Monthly CFP, optional weekly grants, and bot LaunchAgent templates. |
| `install.sh`, `uninstall.sh` | Per-user install to `~/Library/Application Support/ResearchScanners`. |
| `tests/` | Offline unit + end-to-end tests with mock fixtures. `TEST-OUTPUT.txt` is the full passing run; `run_checks.sh` regenerates it. |

## Commands

```bash
RS=~/Library/Application\ Support/ResearchScanners
PY="$RS/.venv/bin/python"
"$PY" "$RS/cli.py" --home "$RS" --doctor                 # every check, incl. live source URLs
"$PY" "$RS/cli.py" --home "$RS" --dry-run grants         # print digest only
"$PY" "$RS/cli.py" --home "$RS" grants --topic "family therapy"
"$PY" "$RS/cli.py" --home "$RS" cfps --journal rel       # one journal
"$PY" "$RS/cli.py" --home "$RS" status                   # sources needing check
```

## Known limits

- Several publisher pages (Wiley, Elsevier/ScienceDirect, parts of Taylor & Francis and
  SAGE) refused automated fetches from the build machine, so their URLs follow each
  publisher's pattern and are marked `verified: "no"` or `"pattern"`. Run `--doctor` from
  the Mac in Qatar to confirm them. ScienceDirect's robots.txt disallows crawling, so the two
  Elsevier journals will show under Sources Needing Check until you swap in an allowed page
  or an RSS feed.
- Grants.gov eligibility is always "Verify on source page": the search API results carry
  no eligibility wording (the international filter is applied in the query), and the bundle
  doesn't paraphrase it.
- Single-page sources (QRDI programme page, Templeton, Spencer, Wellcome Discovery) produce
  one record per page; a changed deadline on that page is picked up, but a new call on a
  different page needs a new entry in `grant_sources.yaml`.
