# secondbrain-builds

| Build | What it is |
|---|---|
| [`secondbrain-voice/`](secondbrain-voice/) | M6 Mac mini voice-to-Obsidian pipeline: C19 recorder → KhanServer SMB → MacWhisper Pro (WhisperKit / Qwen3-ASR, whisper.cpp fallback) → local Ollama → Obsidian Voice Log + UGOS Uliya KB, with a clinical/PHI exclusion guard. Start with its [README](secondbrain-voice/README.md) and [Day-1 checklist](secondbrain-voice/docs/DAY1-CHECKLIST.md). |
| [`kanban-agents/`](kanban-agents/) | Self-learning 4-tier Obsidian Kanban triage for the M6 Mac mini: local Ollama gatekeeper with a hard clinical/PHI block, role-isolated agents, calibration with per-rule graduation, and a Telegram work bot driving a deterministic drafts-only executor. Start with its [README](kanban-agents/README.md) and [Day-1 setup](kanban-agents/docs/DAY1-SETUP.md). |
