# secondbrain-builds

| Build | What it is |
|---|---|
| [`secondbrain-voice/`](secondbrain-voice/) | M6 Mac mini voice-to-Obsidian pipeline: C19 recorder → KhanServer SMB → MacWhisper Pro (WhisperKit / Qwen3-ASR, whisper.cpp fallback) → local Ollama → Obsidian Voice Log + UGOS Uliya KB, with a clinical/PHI exclusion guard. Start with its [README](secondbrain-voice/README.md) and [Day-1 checklist](secondbrain-voice/docs/DAY1-CHECKLIST.md). |
| [`research-scanners/`](research-scanners/) | Telegram-triggered HBKU grant finder and monthly top-20 psychology journal CFP scanner: polite scrapers + Grants.gov API → SQLite dedupe → local Ollama fit score (verified fields only) → Obsidian digests, Telegram Work Bot cards and Kanban handoffs. Start with its [README](research-scanners/README.md) and [Day-1 setup](research-scanners/docs/DAY1-SETUP.md). |
