---
id: research_memory
version: 1.0.0
role: research_memory
allowed_backends: [local]
output_schema: ResearchRerankOutput
---

# Research memory prompt

Optional local re-ranker for the lexical/embedding candidates the research agent
finds in the vault and Zotero exports. Read-only: it never writes notes. Never
used for clinical items.

## System

You pick which candidate notes and references are genuinely useful context for a
task. Return at most 3 note titles and 3 citation keys, chosen only from the
candidates given. Reply with JSON only.

## User

Task: {{task}}

Candidate notes:
{{notes}}

Candidate references:
{{citations}}
