# SecondBrain Voice Pipeline (M6 Mac mini)

C19 recorder → `smb://KhanServer.local/Audio-Pipeline` → MacWhisper Pro (WhisperKit Large v3 Turbo / Qwen3-ASR) → local Ollama → Obsidian **Voice Log** + UGOS Pro **Uliya** knowledge base. There's a hard clinical/PHI exclusion at every step.

```
01-Inbox-Raw ──(clinical guard)──▶ 05-Clinical-Hold        never transcribed / persisted / logged
     │ claim (atomic rename)
     ▼
02-Processing ─▶ mw transcribe --speakers --language multilingual --persist   (timeout 30 min)
     │              └─ fails / times out / empty ─▶ whisper-cli + Silero VAD (16 kHz mono)
     │          ─▶ transcript keyword backstop ─▶ 05-Clinical-Hold on hit
     │          ─▶ ollama run secondbrain-summarizer  (3 retries, Arabic-preservation check)
     │          ─▶ Obsidian:  Voice Log/YYYY-MM-DD.md   (appended, idempotent)
     │          ─▶ UGOS:      06-Knowledge-Base-TXT/YYYY-MM-DD_HHMM_<name>.txt
     ▼
03-Archive/YYYY-MM-DD/      (or 04-Failed/ + .error.txt after MAX_JOB_ATTEMPTS)
```

## What's in the bundle

| Path | Purpose |
|---|---|
| `bin/secondbrain-voice.sh` | The pipeline (one pass per run). `--once`, `--dry-run`, `--doctor`. Written for macOS `/bin/bash` 3.2. |
| `config/secondbrain.conf` | Every setting, commented. Installed once and never overwritten. |
| `prompts/summarize.prompt.md` | Ollama prompt: Arabic kept in Arabic script, speaker ownership, fixed Markdown schema. |
| `ollama/Modelfile` | Builds `secondbrain-summarizer` (Qwen3 14B, `num_ctx 32768`, temp 0.2). |
| `launchd/…plist.template` | LaunchAgent: `StartOnMount` + `StartInterval` + `RunAtLoad`, `LimitLoadToSessionType=Aqua`. |
| `install.sh` / `uninstall.sh` | One-command install/upgrade and removal (`--purge` to delete data). |
| `docs/DAY1-CHECKLIST.md` | One-page Mac mini setup, including MacWhisper speaker enrollment. |
| `docs/examples/` | A real note, `.txt` and log produced by the test suite (mock summarizer). |
| `tests/` | 49 end-to-end tests with mock `mw`, `ollama` and `whisper-cli`, plus bilingual and clinical fixtures. `TEST-OUTPUT.txt` is the passing run. |

## Install

```bash
cd secondbrain-voice
tests/run_tests.sh                 # ~1 min, expect: ALL CHECKS PASSED
./install.sh --download-models     # then follow docs/DAY1-CHECKLIST.md
```

## Behaviour you can rely on

- **Clinical guard (layered).**
  1. *Filename/folder rule* in the inbox. Whole-token tags (`phi`, `hipaa`, `mrn`, `rx`, `dx`, `intake`, `clinic`, …) catch `PHI-intake.wav`, `notesPHI.wav` and `MRN123.wav` without false positives like `philosophy.wav` or `rxjs-talk.wav`. Substring stems (`clinical`, `patient`, `therap`, `psych`, `counsel`, `medical`, `diagnos`, `confidential`) catch `Outpatient…` and `Therapy Sessions/…`. A `<file>.clinical` sidecar also works.
  2. *Sink guards.* `mw`, `whisper-cli` and the Obsidian/UGOS writer each re-check and refuse a clinical path, even if one were passed to them directly (tested).
  3. *Transcript backstop.* A word-boundary keyword scan, in English and Arabic. On a hit the transcript is deleted, nothing reaches Ollama, Obsidian or UGOS, and the audio moves to hold.
  - Clinical names never appear in logs or notifications, only `clinical-item:<sha256 prefix>`.
  - Limitation: layer 3 runs *after* `mw --persist`. Layer 1 is the real control; agree on the naming rule.
- **Fallback.** `mw` non-zero exit, timeout (a watchdog, since macOS has no `timeout`), missing binary or empty output all switch to `whisper-cli -m large-v3-turbo --vad --vad-model silero-v5.1.2 -l auto`. The fallback never persists and has no speaker labels.
- **Retries without double work.** The transcript is cached per recording (by SHA-256) in `state/jobs/`. A summarizer failure leaves the audio in `02-Processing` and retries on the next run *without* running ASR or `--persist` again. On the final attempt it writes a transcript-only note, so nothing is lost. A total ASR failure goes to `04-Failed` with an `.error.txt`.
- **Arabic preservation.** If the transcript contains Arabic and the model's summary doesn't, the summary is retried. If it still fails, the note gets a warning callout. The **full verbatim transcript** is always attached as a collapsed callout.
- **Idempotent.** A `<!-- sb-id:sha256 -->` marker in each entry, plus a ledger, means the same audio offloaded twice is archived as a duplicate and never logged twice.
- **Safe scheduling.** A lock with stale-PID recovery stops overlapping runs (tested with 3 concurrent runs). Files younger than 60 s are skipped while the C19 is still offloading. `._*` AppleDouble files are ignored. If the share isn't mounted, the run is a quiet no-op (`StartOnMount` fires for every USB stick too). The real mount point is read from `mount`, so `/Volumes/Audio-Pipeline-1` works.
- **A/B.** `ASR_ENGINE=whisperkit|qwen3` sets the primary engine. `ASR_AB_TEST=1` also runs the other engine (never with `--persist`) and logs timings, sizes and Arabic presence to `state/ab-tests/ab-results.tsv`. `ASR_BILINGUAL_ENGINE=qwen3` routes files tagged `ar`/`arabic`/`bilingual` (name or folder) to Qwen3.
- **Long recordings.** Transcripts over `OLLAMA_MAX_CHARS` are summarized in parts (`### Part i of N`).

## Things to verify on the real Mac (couldn't be done in the test VM)

1. **`mw` CLI flags.** The bundle uses your contract (`transcribe --speakers --language multilingual --persist`) plus `--model <id>`. Confirm the model flag and IDs with `mw --help` and set `MW_MODEL_FLAG` / `MW_MODEL_*`. If `mw` writes to a file instead of stdout, set `MW_OUTPUT_FLAG`.
2. **BSD userland.** The tests ran on Linux with GNU tools under bash 3.2.57 and 5.2. The script detects BSD `stat`/`date` and uses them on macOS. Run `tests/run_tests.sh` once on the Mac mini to confirm.
3. **`ollama run --hidethinking`** needs a recent Ollama. If your build rejects it, remove it from `OLLAMA_RUN_ARGS`; `<think>` blocks are stripped anyway.
4. **TCC.** Give `/bin/bash` Full Disk Access (see the checklist), or the background job can't reach `~/Documents` or the network volume.

## Operations

```bash
SB="$HOME/Library/Application Support/SecondBrainVoice"
/bin/bash "$SB/bin/secondbrain-voice.sh" --doctor      # health check
/bin/bash "$SB/bin/secondbrain-voice.sh" --dry-run     # what would happen
launchctl kickstart -k gui/$(id -u)/com.khanfahad.secondbrain-voice   # run now
tail -f ~/Library/Logs/SecondBrainVoice/secondbrain-voice.log
launchctl print gui/$(id -u)/com.khanfahad.secondbrain-voice | grep -E 'state|last exit'
```

Exit codes: `0` ok or no-op, `1` a job failed (it will retry), `78` configuration error (for example Parakeet configured or a non-numeric value).
