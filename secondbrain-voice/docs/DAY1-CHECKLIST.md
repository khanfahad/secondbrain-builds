# Day-1 Mac mini setup checklist: SecondBrain Voice Pipeline

Allow about 60–90 minutes, most of it model downloads. Do the steps in order and tick each one off.

**1. Base system**
- [ ] Sign in to the Mac mini with your normal (non-admin day-to-day) account and install all macOS updates.
- [ ] System Settings › Energy: turn on **Prevent automatic sleeping**, **Wake for network access** and **Start up automatically after a power failure**. The LaunchAgent only runs while you're logged in to the GUI.
- [ ] Install Homebrew, then run `brew install whisper-cpp ffmpeg shellcheck`.
- [ ] Install the **Ollama** app (ollama.com), open it once, and check that it's running in the menu bar.

**2. MacWhisper Pro**
- [ ] Install MacWhisper Pro, activate the license, and enable its command-line tool. Check: `ls -l /usr/local/bin/mw`.
- [ ] Download **WhisperKit Large v3 Turbo** (primary) and **Qwen3-ASR** (A/B). Don't download or select Parakeet; the pipeline refuses to start if Parakeet is configured.
- [ ] Run `mw --help` and `mw transcribe --help`. Write down: (a) the flag that selects a model, (b) the exact model IDs, (c) whether the transcript goes to stdout or a file. Put them in `secondbrain.conf` as `MW_MODEL_FLAG`, `MW_MODEL_WHISPERKIT`, `MW_MODEL_QWEN3` and `MW_OUTPUT_FLAG`.

**3. Enroll speakers (2–3 voices)**
- [ ] For each person (you first, then 1–2 frequent speakers), record **2–3 clean samples of 20–40 s**, each in a quiet room at normal speaking distance from the C19. Include **one English sample and one Arabic sample** per person so the voice profile covers both languages.
- [ ] In MacWhisper Pro's speaker recognition settings, create a speaker per person and attach their samples. Use the **exact label** you want in your notes. Your own label must match `SPEAKER_ME` (default `Fahad`).
- [ ] Check: run `mw transcribe --speakers --language multilingual <a 2-person test file>` and confirm the right names appear.

**4. NAS share (KhanServer)**
- [ ] Finder › Go › Connect to Server › `smb://KhanServer.local/Audio-Pipeline`, sign in, and tick **Remember this password in my keychain**.
- [ ] Check that it mounts at `/Volumes/Audio-Pipeline` and that `01-Inbox-Raw` exists. The other folders (02–06) are created on the first run.
- [ ] In UGOS Pro, point the **Uliya Knowledge Base** at `06-Knowledge-Base-TXT` **only**. Never index `05-Clinical-Hold` or `03-Archive`, and restrict `05-Clinical-Hold` to your NAS account.

**5. Clinical naming rule (agree on it now)**
- [ ] Any clinical or PHI recording needs one of: `clinical`, `PHI` or `patient` in its filename, **or** to live in a `Clinical/` folder, **or** a sidecar file `<name>.clinical`. Those files go straight to `05-Clinical-Hold`: no transcription, no `--persist`, no Obsidian, no UGOS.
- [ ] The transcript keyword scan is only a backstop. It runs *after* MacWhisper has already persisted the file, so the filename rule is the control that matters.

**6. Install and verify**
- [ ] `git clone` the repo, `cd secondbrain-voice`, then run `tests/run_tests.sh`. Expect **ALL CHECKS PASSED**. This is the first run on macOS's own BSD tools.
- [ ] `./install.sh --download-models` (fetches the whisper.cpp fallback model and Silero VAD, builds the `secondbrain-summarizer` Ollama model, and loads the LaunchAgent).
- [ ] Edit `~/Library/Application Support/SecondBrainVoice/secondbrain.conf` with the values from step 2, then run `…/bin/secondbrain-voice.sh --doctor` until there are no `[FAIL]` lines.
- [ ] System Settings › Privacy & Security › **Full Disk Access** › `+` › press ⌘⇧G and enter `/bin/bash`. Without this, the background job can't read the network volume or write to `~/Documents`. Approve any "Network Volumes" or "Documents" prompts too.

**7. Smoke tests (about 10 min)**
- [ ] Copy a short **non-clinical** bilingual test recording into `01-Inbox-Raw`, wait 60 s, run `…/secondbrain-voice.sh --dry-run`, then `launchctl kickstart -k gui/$(id -u)/com.khanfahad.secondbrain-voice`.
- [ ] Check: `Voice Log/YYYY-MM-DD.md` exists with the Arabic in Arabic script, the `.txt` is in `06-Knowledge-Base-TXT`, and the audio is in `03-Archive/YYYY-MM-DD/`.
- [ ] Copy in a dummy file named `test_clinical_20261210.wav` (silence; never real PHI). Confirm it lands in `05-Clinical-Hold` with **no** note and **no** MacWhisper library entry, and that the log shows only `clinical-item:<hash>`.
- [ ] Fallback drill: set `MW_BIN="/nonexistent"`, run it again on a test file, and confirm the note says *whisper-cli fallback*. Then **revert** the setting.

**8. Week 1**
- [ ] Optionally set `ASR_AB_TEST=1` for bilingual days, then compare `state/ab-tests/ab-results.tsv` and the side-by-side transcripts, and set `ASR_ENGINE` (or `ASR_BILINGUAL_ENGINE="qwen3"`) to the winner.
- [ ] Check `~/Library/Logs/SecondBrainVoice/secondbrain-voice.log` and `04-Failed/` once a day.
