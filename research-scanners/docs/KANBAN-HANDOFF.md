# Kanban handoff format (`kanban-agents/handoff` v1.0)

The repo had no `kanban-agents/` folder or schema when this bundle was built, so
research-scanners defines this one. If your kanban agent already expects a
different shape, change `outputs/kanban.py` (one function) and these docs.

## Where files go

Each **Add to Kanban (High)** or **Add to Kanban (Moderate)** press in Telegram writes
two files to the inbox folder (`paths.kanban_inbox_dir` in `config/settings.yaml`,
default `~/Documents/Obsidian/SecondBrain/kanban-agents/inbox/`):

- `rs-<item_id>.json`: the machine-readable card, below.
- `rs-<item_id>.md`: the same card as an Obsidian note with YAML frontmatter and a
  checklist.

`item_id` is a 16-hex-character hash of kind, source, URL and title, so pressing the
button again overwrites the same pair (and updates the priority) instead of
creating a duplicate. Files are written atomically (temp file, then rename), so a
watcher never sees half a file.

## JSON fields

| Field | Type | Notes |
|---|---|---|
| `schema` | string | Always `kanban-agents/handoff` |
| `schema_version` | string | `1.0` |
| `id` | string | `rs-<item_id>` |
| `created_at_utc` | string | ISO 8601, `Z` suffix |
| `created_by` | string | `research-scanners` |
| `column` | string | Always `Backlog`; the kanban agent moves it |
| `priority` | string | `High` or `Moderate` |
| `type` | string | `grant` or `cfp` |
| `title` | string | Verbatim from the source |
| `source.name`, `source.url`, `source.scraped_at_utc` | strings | Scraper-verified |
| `deadline.raw` | string | Verbatim snippet, or `Verify on source page` |
| `deadline.date` | string or null | `YYYY-MM-DD` when a full date was parsed |
| `eligibility` | string | Verbatim sentence, or `Verify on source page` |
| `fit.score`, `fit.summary`, `fit.method` | int, string, string | Advisory only (Ollama or keyword fallback) |
| `tags` | list | `research`, the type, the priority |
| `next_action` | string | Fixed reminder to confirm on the source page |

Only `fit` comes from the model. Every other field is copied from the fetched page
or API response, never generated.

## Example (mock values)

```json
{
  "schema": "kanban-agents/handoff",
  "schema_version": "1.0",
  "id": "rs-0123456789abcdef",
  "created_at_utc": "2026-12-10T07:00:00Z",
  "created_by": "research-scanners",
  "column": "Backlog",
  "priority": "High",
  "type": "grant",
  "title": "Mock: Research on Religion, Family and Mental Health",
  "source": {
    "name": "Grants.gov (US federal; international-eligible filter)",
    "url": "https://www.grants.gov/search-results-detail/900001",
    "scraped_at_utc": "2026-12-10T07:00:00Z"
  },
  "deadline": {"raw": "03/15/2027", "date": "2027-03-15"},
  "eligibility": "Verify on source page",
  "fit": {"score": 4, "summary": "Two sentences from the model.", "method": "ollama:secondbrain-summarizer"},
  "tags": ["research", "grant", "high"],
  "next_action": "Open the source page and confirm the deadline and eligibility."
}
```
