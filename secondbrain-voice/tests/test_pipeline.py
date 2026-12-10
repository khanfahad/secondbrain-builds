#!/usr/bin/env python3
"""
End-to-end tests for the SecondBrain Voice pipeline.

Every test builds a throwaway sandbox (its paths contain spaces on purpose)
holding a fake SMB share, an Obsidian vault and a UGOS export folder, then
runs the REAL bin/secondbrain-voice.sh against mock `mw`, `whisper-cli`,
`ollama`, `ffmpeg`, `osascript`, `mount`, `launchctl` and `plutil` binaries.

Set SB_TEST_BASH to choose the interpreter (for example a bash 3.2.57 build,
to match macOS /bin/bash). All transcript fixtures are synthetic: no real
people, no real health information.
"""
import os
import plistlib
import re
import shutil
import subprocess
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPT = os.path.join(ROOT, "bin", "secondbrain-voice.sh")
MOCKS = os.path.join(HERE, "mocks")
FIX = os.path.join(HERE, "fixtures")
BASH = os.environ.get("SB_TEST_BASH", "/bin/bash")
ARABIC = re.compile("[؀-ۿ]")
DATE = "2026-12-10"


def _read(path, mode="r", encoding=None, errors=None):
    if "b" in mode:
        with open(path, mode) as f:
            return f.read()
    with open(path, mode, encoding=encoding or "utf-8", errors=errors) as f:
        return f.read()


def _write(path, mode="w", encoding=None, data=""):
    with open(path, mode, **({} if "b" in mode else {"encoding": encoding or "utf-8"})) as f:
        f.write(data)


def fx(name):
    return os.path.join(FIX, name)


class Sandbox:
    def __init__(self):
        self.root = tempfile.mkdtemp(prefix="sb test root ")
        j = lambda *p: os.path.join(self.root, *p)
        self.home = j("Home Dir")
        self.sb_home = os.path.join(self.home, "Library", "Application Support", "SecondBrainVoice")
        self.state = os.path.join(self.sb_home, "state")
        self.logs = os.path.join(self.home, "Library", "Logs", "SecondBrainVoice")
        self.share = j("Volumes", "Audio Pipeline")
        self.inbox = os.path.join(self.share, "01-Inbox-Raw")
        self.processing = os.path.join(self.share, "02-Processing")
        self.archive = os.path.join(self.share, "03-Archive")
        self.failed = os.path.join(self.share, "04-Failed")
        self.hold = os.path.join(self.share, "05-Clinical-Hold")
        self.ugos = os.path.join(self.share, "06-Knowledge-Base-TXT")
        self.vault = os.path.join(self.home, "Documents", "Obsidian", "SecondBrain")
        self.voice_log = os.path.join(self.vault, "Voice Log")
        self.tools = j("Tool Bin")
        self.mocklog = j("mock logs")
        self.models = os.path.join(self.sb_home, "models")
        for d in (self.inbox, self.vault, self.tools, self.mocklog, self.models):
            os.makedirs(d, exist_ok=True)
        for t in ("mw", "whisper-cli", "ollama"):
            shutil.copy2(os.path.join(MOCKS, t), os.path.join(self.tools, t))
        for m in ("ggml-large-v3-turbo.bin", "ggml-silero-v5.1.2.bin"):
            _write(os.path.join(self.models, m), "wb", data=b"fake-model")
        self.conf_path = os.path.join(self.sb_home, "secondbrain.conf")
        self.env_extra = {"MOCK_MW_TRANSCRIPT": fx("transcript_bilingual.txt"),
                          "MOCK_WHISPER_TRANSCRIPT": fx("transcript_fallback.txt")}
        self.config()

    def config(self, **over):
        cfg = {
            "SMB_URL": "smb://KhanServer.local/Audio-Pipeline",
            "SMB_MOUNT": self.share,
            "REQUIRE_MOUNT": "0",
            "AUTO_MOUNT": "0",
            "UGOS_EXPORT_DIR": self.ugos,
            "OBSIDIAN_VOICE_LOG_DIR": self.voice_log,
            "MW_BIN": os.path.join(self.tools, "mw"),
            "WHISPER_CLI_BIN": os.path.join(self.tools, "whisper-cli"),
            "WHISPER_MODEL": os.path.join(self.models, "ggml-large-v3-turbo.bin"),
            "WHISPER_VAD_MODEL": os.path.join(self.models, "ggml-silero-v5.1.2.bin"),
            "OLLAMA_BIN": os.path.join(self.tools, "ollama"),
            "OLLAMA_RETRY_DELAY_SEC": "0",
            "MW_TIMEOUT_SEC": "20",
            "PROMPT_TEMPLATE": os.path.join(ROOT, "prompts", "summarize.prompt.md"),
        }
        cfg.update({k: str(v) for k, v in over.items()})
        os.makedirs(self.sb_home, exist_ok=True)
        # Start from the shipped config so the real defaults are exercised.
        shipped = _read(os.path.join(ROOT, "config", "secondbrain.conf"), encoding="utf-8")
        lines = [shipped, "\n# --- test overrides ---"]
        for k, v in cfg.items():
            lines.append('%s="%s"' % (k, v.replace('"', '\\"')))
        _write(self.conf_path, "w", encoding="utf-8", data="\n".join(lines) + "\n")

    def add_audio(self, rel, age=3600, content=None, base=None):
        p = os.path.join(base or self.inbox, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        data = content if content is not None else ("RIFF-fake-audio:" + rel).encode()
        _write(p, "wb", data=data)
        t = time.time() - age
        os.utime(p, (t, t))
        return p

    def run(self, *args, timeout=120, **env_over):
        env = {
            "PATH": MOCKS + ":" + os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": self.home,
            "SB_HOME": self.sb_home,
            "SB_CONFIG": self.conf_path,
            "MOCK_LOG_DIR": self.mocklog,
            "SB_VERBOSE": "0",
        }
        env.update(self.env_extra)
        env.update({k: str(v) for k, v in env_over.items()})
        args = args or ("--once",)
        return subprocess.run([BASH, SCRIPT] + list(args), env=env, capture_output=True,
                              timeout=timeout, text=True, encoding="utf-8", errors="replace")

    def calls(self, tool):
        p = os.path.join(self.mocklog, tool + ".calls")
        if not os.path.exists(p):
            return []
        out = []
        for line in _read(p, encoding="utf-8", errors="replace").splitlines():
            parts = line.split("\x1f")
            out.append(parts[1:])
        return out

    def note(self, date=DATE):
        p = os.path.join(self.voice_log, date + ".md")
        return _read(p, encoding="utf-8") if os.path.exists(p) else None

    def log(self):
        p = os.path.join(self.logs, "secondbrain-voice.log")
        return _read(p, encoding="utf-8", errors="replace") if os.path.exists(p) else ""

    def files(self, d):
        out = []
        for r, _, fs in os.walk(d):
            for f in fs:
                out.append(os.path.relpath(os.path.join(r, f), d))
        return sorted(out)

    def all_text_under(self, d):
        buf = ""
        for r, _, fs in os.walk(d):
            for f in fs:
                buf += f + "\n" + _read(os.path.join(r, f), encoding="utf-8", errors="replace")
        return buf

    def prompts(self):
        return [_read(os.path.join(self.mocklog, f), encoding="utf-8")
                for f in sorted(os.listdir(self.mocklog)) if f.startswith("ollama.prompt.")]

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)


class Base(unittest.TestCase):
    def setUp(self):
        self.sb = Sandbox()

    def tearDown(self):
        if os.environ.get("SB_KEEP_SANDBOX") != "1":
            self.sb.cleanup()

    def assertRc(self, r, rc):
        self.assertEqual(r.returncode, rc, "rc=%s\nSTDOUT:\n%s\nSTDERR:\n%s\nLOG:\n%s"
                         % (r.returncode, r.stdout, r.stderr, self.sb.log()))


# --------------------------------------------------------------------------
class T01_HappyPath(Base):
    def test_bilingual_recording_end_to_end(self):
        sb = self.sb
        sb.add_audio("C19_20261210_091500.wav")
        r = sb.run()
        self.assertRc(r, 0)

        # mw called once, with the exact primary contract + persist
        mw = sb.calls("mw")
        self.assertEqual(len(mw), 1)
        a = mw[0]
        self.assertEqual(a[:4], ["transcribe", "--speakers", "--language", "multilingual"])
        self.assertIn("--persist", a)
        self.assertEqual(a[a.index("--model") + 1], "whisperkit-large-v3-turbo")
        self.assertTrue(a[-1].endswith("02-Processing/C19_20261210_091500.wav"))
        self.assertEqual(sb.calls("whisper-cli"), [], "fallback must not run on success")
        self.assertFalse(any("parakeet" in x.lower() for c in mw for x in c))

        # Obsidian daily note
        note = sb.note()
        self.assertIsNotNone(note, "daily note not created")
        self.assertTrue(note.startswith("---\ndate: 2026-12-10\ntype: voice-log\n"))
        self.assertIn("# Voice Log · 2026-12-10", note)
        self.assertIn("## 09:15 · Friday halaqa planning", note)
        self.assertIn("**Speakers:** Fahad, Speaker 2", note)
        self.assertIn("### Action Items", note)
        self.assertIn("(owner: Fahad)", note)
        self.assertIn("«وعليكم السلام. أقترح أن نبدأ بعد صلاة المغرب مباشرة.»", note,
                      "summary must carry original Arabic script")
        self.assertIn("> [!quote]- Full transcript (verbatim)", note)
        self.assertIn("> [00:00:20] Speaker 2: وأنا سأرسل الدعوات للعائلات.", note)
        self.assertNotIn("\r", note)
        self.assertNotIn("\x1b", note)
        self.assertNotIn("### Title", note, "title section is lifted into the heading")
        self.assertEqual(note.count("<!-- sb-id:"), 1)

        # Prompt was rendered correctly
        p = sb.prompts()
        self.assertEqual(len(p), 1)
        self.assertNotIn("{{", p[0])
        self.assertIn('The owner of the recorder is "Fahad"', p[0])
        self.assertIn("Recording date: 2026-12-10", p[0])
        self.assertIn("سأحجز القاعة يوم الأربعاء", p[0])
        self.assertIn("Speaker labels seen: Fahad, Speaker 2", p[0])
        oc = sb.calls("ollama")
        self.assertEqual(oc[0][:2], ["run", "secondbrain-summarizer"])
        self.assertIn("--hidethinking", oc[0])

        # UGOS clean txt
        self.assertEqual(sb.files(sb.ugos), ["2026-12-10_0915_C19_20261210_091500.txt"])
        txt = _read(os.path.join(sb.ugos, "2026-12-10_0915_C19_20261210_091500.txt"), encoding="utf-8")
        for md in ("###", "**", "> [!", "- [ ]", "`", "#voice-log"):
            self.assertNotIn(md, txt, "markdown residue %r in UGOS txt" % md)
        self.assertIn("Title: Friday halaqa planning", txt)
        self.assertIn("FULL TRANSCRIPT", txt)
        self.assertIn("Book the hall by Wednesday (owner: Fahad)", txt)
        self.assertIn("وأنا سأرسل الدعوات للعائلات", txt)
        txt.encode("utf-8")

        # File lifecycle
        self.assertEqual(sb.files(sb.inbox), [])
        self.assertEqual(sb.files(sb.processing), [])
        self.assertEqual(sb.files(sb.archive), ["2026-12-10/C19_20261210_091500.wav"])
        self.assertEqual(os.listdir(os.path.join(sb.state, "jobs")), [], "job cache cleaned")
        ledger = _read(os.path.join(sb.state, "processed.tsv"))
        self.assertIn("\t2026-12-10\tC19_20261210_091500.wav\tok\t", ledger)
        self.assertFalse(os.path.exists(os.path.join(sb.state, "run.lock")), "lock released")
        self.assertTrue(any("display notification" in " ".join(c) for c in sb.calls("osascript")))

    def test_second_recording_appends_and_rerun_is_idempotent(self):
        sb = self.sb
        sb.add_audio("C19_20261210_091500.wav")
        self.assertRc(sb.run(), 0)
        sb.env_extra["MOCK_MW_TRANSCRIPT"] = fx("transcript_english.txt")
        sb.add_audio("C19_20261210_143000.wav")
        self.assertRc(sb.run(), 0)
        note = sb.note()
        self.assertEqual(note.count("<!-- sb-id:"), 2)
        self.assertEqual(note.count("# Voice Log · 2026-12-10"), 1)
        self.assertLess(note.index("## 09:15"), note.index("## 14:30"))
        # No new work on an empty inbox
        before = len(sb.calls("mw"))
        self.assertRc(sb.run(), 0)
        self.assertEqual(len(sb.calls("mw")), before)
        self.assertEqual(sb.note(), note)

    def test_duplicate_content_is_not_logged_twice(self):
        sb = self.sb
        sb.add_audio("C19_20261210_091500.wav", content=b"same-bytes")
        self.assertRc(sb.run(), 0)
        sb.add_audio("C19_20261210_091500 copy.wav", content=b"same-bytes")
        self.assertRc(sb.run(), 0)
        self.assertEqual(len(sb.calls("mw")), 1, "duplicate must not be re-transcribed")
        self.assertEqual(sb.note().count("<!-- sb-id:"), 1)
        self.assertEqual(len(sb.files(os.path.join(sb.archive, DATE))), 2)

    def test_ignores_appledouble_partial_and_non_audio(self):
        sb = self.sb
        sb.add_audio("._C19_20261210_091500.wav")
        sb.add_audio(".DS_Store")
        sb.add_audio("readme.txt")
        sb.add_audio(".incoming-C19_x.wav.part")
        r = sb.run()
        self.assertRc(r, 0)
        self.assertEqual(sb.calls("mw"), [])
        self.assertEqual(len(sb.files(sb.inbox)), 4)

    def test_file_still_arriving_is_skipped(self):
        sb = self.sb
        sb.add_audio("C19_20261210_091500.wav", age=5)
        self.assertRc(sb.run(), 0)
        self.assertEqual(sb.files(sb.inbox), ["C19_20261210_091500.wav"])
        self.assertEqual(sb.calls("mw"), [])

    def test_mtime_used_when_filename_has_no_date(self):
        sb = self.sb
        p = sb.add_audio("voice memo.m4a")
        t = time.mktime(time.strptime("2026-11-03 08:05", "%Y-%m-%d %H:%M"))
        os.utime(p, (t, t))
        self.assertRc(sb.run(), 0)
        self.assertIsNotNone(sb.note("2026-11-03"))
        self.assertIn("## 08:05 · ", sb.note("2026-11-03"))


# --------------------------------------------------------------------------
class T02_Fallback(Base):
    def _assert_fallback_note(self):
        sb = self.sb
        wc = sb.calls("whisper-cli")
        self.assertEqual(len(wc), 1)
        a = wc[0]
        self.assertIn("--vad", a)
        self.assertEqual(a[a.index("--vad-model") + 1], os.path.join(sb.models, "ggml-silero-v5.1.2.bin"))
        self.assertEqual(a[a.index("-m") + 1], os.path.join(sb.models, "ggml-large-v3-turbo.bin"))
        self.assertEqual(a[a.index("-l") + 1], "auto")
        self.assertIn("-otxt", a)
        self.assertNotIn("--persist", a)
        self.assertTrue(a[a.index("-f") + 1].endswith("fallback-16k.wav"), "audio is converted to 16 kHz first")
        self.assertEqual(len(sb.calls("ffmpeg")), 1)
        note = sb.note()
        self.assertIsNotNone(note)
        self.assertIn("whisper-cli fallback (ggml-large-v3-turbo.bin + Silero VAD)", note)
        self.assertIn("وعليكم السلام", note)
        self.assertEqual(sb.files(sb.archive), ["2026-12-10/C19_20261210_091500.wav"])

    def test_fallback_when_mw_fails(self):
        self.sb.add_audio("C19_20261210_091500.wav")
        r = self.sb.run(MOCK_MW_MODE="fail")
        self.assertRc(r, 0)
        self._assert_fallback_note()
        self.assertIn("primary ASR failed (mw exit 1", self.sb.log())

    def test_fallback_when_mw_times_out(self):
        self.sb.config(MW_TIMEOUT_SEC=2)
        self.sb.add_audio("C19_20261210_091500.wav")
        t0 = time.time()
        r = self.sb.run(MOCK_MW_MODE="hang")
        elapsed = time.time() - t0
        self.assertRc(r, 0)
        self.assertLess(elapsed, 20, "watchdog must kill hung mw")
        self._assert_fallback_note()
        self.assertIn("mw timed out after 2s", self.sb.log())

    def test_fallback_when_mw_returns_empty(self):
        self.sb.add_audio("C19_20261210_091500.wav")
        self.assertRc(self.sb.run(MOCK_MW_MODE="empty"), 0)
        self._assert_fallback_note()
        self.assertIn("mw produced an empty transcript", self.sb.log())

    def test_fallback_when_mw_binary_missing(self):
        self.sb.config(MW_BIN="/nonexistent/mw")
        self.sb.add_audio("C19_20261210_091500.wav")
        self.assertRc(self.sb.run(), 0)
        self._assert_fallback_note()

    def test_both_engines_fail_retry_then_failed_folder(self):
        sb = self.sb
        sb.config(MAX_JOB_ATTEMPTS=2)
        sb.add_audio("C19_20261210_091500.wav")
        r1 = sb.run(MOCK_MW_MODE="fail", MOCK_WHISPER_MODE="fail")
        self.assertRc(r1, 1)
        self.assertEqual(sb.files(sb.processing), ["C19_20261210_091500.wav"], "kept for retry")
        self.assertIsNone(sb.note())
        r2 = sb.run(MOCK_MW_MODE="fail", MOCK_WHISPER_MODE="fail")
        self.assertRc(r2, 1)
        self.assertEqual(sb.files(sb.processing), [])
        self.assertEqual(sb.files(sb.failed), ["C19_20261210_091500.wav", "C19_20261210_091500.wav.error.txt"])
        err = _read(os.path.join(sb.failed, "C19_20261210_091500.wav.error.txt"))
        self.assertIn("attempts: 2", err)
        self.assertIn("whisper-cli exit 3", err)
        self.assertIsNone(sb.note())
        self.assertEqual(sb.files(sb.ugos), [])


# --------------------------------------------------------------------------
CLINICAL_NAMES = [
    "C19_20261210_100000_clinical.wav",
    "PHI-intake_20261210.mp3",
    "notesPHI_20261210.wav",
    "Clinical/C19_20261210_110000.wav",
    "Therapy Sessions/2026-12-10 1300.m4a",
    "Outpatient follow-up 20261210.wav",
    "c19_rx_review_20261210.wav",
    "HIPAA_20261210.wav",
    "MRN12345_20261210.wav",
]
NON_CLINICAL_NAMES = [
    "philosophy-lecture_20261210_150000.wav",
    "graphic-design_20261210_160000.wav",
    "rxjs-talk_20261210_170000.wav",
]


class T03_ClinicalGuard(Base):
    def test_classifier_table(self):
        names = CLINICAL_NAMES + NON_CLINICAL_NAMES
        script = 'SB_SOURCE_ONLY=1; . "$1"; shift; set_defaults; for n in "$@"; do if is_clinical "$n"; then echo "Y|$n"; else echo "N|$n"; fi; done'
        r = subprocess.run([BASH, "-c", script, "x", SCRIPT] + names, capture_output=True, text=True,
                           env={"PATH": os.environ["PATH"], "HOME": self.sb.home, "SB_SOURCE_ONLY": "1"})
        got = dict(l.split("|", 1)[::-1] for l in r.stdout.strip().splitlines())
        for n in CLINICAL_NAMES:
            self.assertEqual(got.get(n), "Y", "should be CLINICAL: %s" % n)
        for n in NON_CLINICAL_NAMES:
            self.assertEqual(got.get(n), "N", "false positive: %s" % n)

    def test_clinical_files_never_reach_mw_obsidian_or_ugos(self):
        sb = self.sb
        for n in CLINICAL_NAMES:
            sb.add_audio(n)
        sb.add_audio("C19_20261210_120000.wav")                   # tagged by sidecar
        sb.add_audio("C19_20261210_120000.wav.clinical", content=b"")
        sb.add_audio("philosophy-lecture_20261210_150000.wav")    # must still be processed
        r = sb.run()
        self.assertRc(r, 0)

        held = sb.files(sb.hold)
        for n in CLINICAL_NAMES:
            self.assertIn(n, held, "not held: " + n)
        self.assertIn("C19_20261210_120000.wav", held)
        self.assertIn("C19_20261210_120000.wav.clinical", held)

        mw_args = "\n".join("\x1f".join(c) for c in sb.calls("mw"))
        self.assertEqual(len(sb.calls("mw")), 1, "only the philosophy lecture is transcribed")
        self.assertIn("philosophy-lecture", mw_args)
        for n in CLINICAL_NAMES + ["C19_20261210_120000.wav"]:
            stem = os.path.splitext(os.path.basename(n))[0]
            self.assertNotIn(stem, mw_args)
            self.assertNotIn(stem, sb.all_text_under(sb.voice_log))
            self.assertNotIn(stem, sb.all_text_under(sb.ugos))
            self.assertNotIn(stem, sb.log(), "clinical filename leaked into log: " + stem)
            self.assertNotIn(stem, "\n".join(sb.prompts()))
        self.assertEqual(sb.calls("whisper-cli"), [])
        self.assertIn("clinical-item:", sb.log())
        self.assertIn("CLINICAL GUARD", sb.log())
        self.assertEqual(len(sb.files(sb.ugos)), 1)
        # Notifications never carry clinical names
        osa = "\n".join(" ".join(c) for c in sb.calls("osascript"))
        self.assertIn("held as clinical", osa)
        for n in CLINICAL_NAMES:
            self.assertNotIn(os.path.splitext(os.path.basename(n))[0], osa)

    def test_clinical_guard_survives_fallback_path(self):
        sb = self.sb
        sb.add_audio("PHI-intake_20261210.mp3")
        self.assertRc(sb.run(MOCK_MW_MODE="fail"), 0)
        self.assertEqual(sb.calls("mw"), [])
        self.assertEqual(sb.calls("whisper-cli"), [])
        self.assertIsNone(sb.note())

    def test_sink_guard_defense_in_depth(self):
        """Even if a clinical path reached the sinks directly, they refuse."""
        sb = self.sb
        target = os.path.join(sb.processing, "Clinical_review_20261210.wav")
        os.makedirs(sb.processing, exist_ok=True)
        _write(target, "wb", data=b"x")
        script = r'''
          . "$1"; detect_userland; load_config; SB_TMP="$2"; LOG_FILE="$3"
          mw_transcribe whisperkit "$4" "$2/out.txt" 1; echo "mw_rc=$?"
          whisper_transcribe "$4" "$2/out2.txt"; echo "whisper_rc=$?"
          write_outputs deadbeef "$4" "" "$2/out.txt" 2026-12-10 10:00 test ok; echo "write_rc=$?"
        '''
        tmp = os.path.join(sb.root, "guard tmp"); os.makedirs(tmp)
        env = {"PATH": MOCKS + ":" + os.environ["PATH"], "HOME": sb.home, "SB_SOURCE_ONLY": "1",
               "SB_CONFIG": sb.conf_path, "MOCK_LOG_DIR": sb.mocklog,
               "MOCK_MW_TRANSCRIPT": fx("transcript_bilingual.txt")}
        r = subprocess.run([BASH, "-c", script, "x", SCRIPT, tmp, os.path.join(tmp, "log"), target],
                           capture_output=True, text=True, env=env)
        self.assertIn("mw_rc=3", r.stdout, r.stderr)
        self.assertIn("whisper_rc=3", r.stdout)
        self.assertIn("write_rc=3", r.stdout)
        self.assertEqual(sb.calls("mw"), [])
        self.assertEqual(sb.calls("whisper-cli"), [])
        self.assertIsNone(sb.note())

    def test_content_scan_backstop_holds_clinical_transcript(self):
        sb = self.sb
        sb.env_extra["MOCK_MW_TRANSCRIPT"] = fx("transcript_clinical_content.txt")
        sb.add_audio("C19_20261210_093000.wav")
        self.assertRc(sb.run(), 0)
        self.assertEqual(sb.files(sb.hold), ["C19_20261210_093000.wav"])
        self.assertIsNone(sb.note())
        self.assertEqual(sb.files(sb.ugos), [])
        self.assertEqual(sb.calls("ollama"), [], "clinical text never sent to the summarizer")
        self.assertEqual(os.listdir(os.path.join(sb.state, "jobs")), [], "transcript discarded")
        self.assertIn("CLINICAL GUARD (content scan)", sb.log())

    def test_content_scan_uses_word_boundaries(self):
        sb = self.sb
        sb.env_extra["MOCK_MW_TRANSCRIPT"] = fx("transcript_impatient.txt")
        sb.add_audio("C19_20261210_093000.wav")
        self.assertRc(sb.run(), 0)
        self.assertIsNotNone(sb.note(), "'impatient' must not trigger the 'patient' rule")

    def test_dry_run_moves_nothing_and_redacts(self):
        sb = self.sb
        sb.add_audio("PHI-intake_20261210.mp3")
        sb.add_audio("C19_20261210_091500.wav")
        r = sb.run("--dry-run")
        self.assertRc(r, 0)
        self.assertIn("DRY-RUN claim: C19_20261210_091500.wav", r.stdout)
        self.assertIn("DRY-RUN clinical-hold: clinical-item:", r.stdout)
        self.assertNotIn("PHI-intake", r.stdout)
        self.assertEqual(len(sb.files(sb.inbox)), 2)
        self.assertEqual(sb.calls("mw"), [])


# --------------------------------------------------------------------------
class T04_Summarizer(Base):
    def test_ollama_transient_failure_retries_in_run(self):
        sb = self.sb
        sb.add_audio("C19_20261210_091500.wav")
        self.assertRc(sb.run(MOCK_OLLAMA_MODE="fail_once"), 0)
        self.assertEqual(len(sb.calls("ollama")), 2)
        self.assertIn("ollama attempt 1/3 failed", sb.log())
        self.assertIn("وعليكم السلام", sb.note())

    def test_ollama_down_retries_across_runs_then_transcript_only_note(self):
        sb = self.sb
        sb.add_audio("C19_20261210_091500.wav")
        for attempt in (1, 2):
            r = sb.run(MOCK_OLLAMA_MODE="fail")
            self.assertRc(r, 1)
            self.assertEqual(sb.files(sb.processing), ["C19_20261210_091500.wav"])
            self.assertIsNone(sb.note())
        self.assertEqual(len(sb.calls("mw")), 1, "transcript cached; ASR (and --persist) not repeated")
        r = sb.run(MOCK_OLLAMA_MODE="fail")
        self.assertRc(r, 0)
        self.assertEqual(len(sb.calls("ollama")), 9, "3 runs x OLLAMA_RETRIES=3")
        note = sb.note()
        self.assertIn("> [!warning] Summary unavailable", note)
        self.assertIn("وأنا سأرسل الدعوات للعائلات", note, "verbatim transcript preserved")
        self.assertEqual(sb.files(sb.archive), ["2026-12-10/C19_20261210_091500.wav"])
        self.assertIn("\tsummary_failed\t", _read(os.path.join(sb.state, "processed.tsv")))
        self.assertIn("Summary unavailable", sb.all_text_under(sb.ugos))

    def test_recovers_after_ollama_comes_back(self):
        sb = self.sb
        sb.add_audio("C19_20261210_091500.wav")
        self.assertRc(sb.run(MOCK_OLLAMA_MODE="fail"), 1)
        self.assertRc(sb.run(), 0)
        self.assertEqual(len(sb.calls("mw")), 1)
        self.assertIn("### Action Items", sb.note())
        self.assertNotIn("Summary unavailable", sb.note())

    def test_arabic_dropped_by_model_is_retried_then_flagged(self):
        sb = self.sb
        sb.add_audio("C19_20261210_091500.wav")
        self.assertRc(sb.run(MOCK_OLLAMA_MODE="drop_arabic"), 0)
        self.assertEqual(len(sb.calls("ollama")), 3)
        note = sb.note()
        self.assertIn("did not reproduce the Arabic script", note)
        self.assertIn("> [00:00:06] Speaker 2: وعليكم السلام", note)

    def test_think_blocks_and_fences_are_stripped(self):
        sb = self.sb
        sb.add_audio("C19_20261210_091500.wav")
        self.assertRc(sb.run(MOCK_OLLAMA_MODE="think"), 0)
        note = sb.note()
        self.assertNotIn("<think>", note)
        self.assertNotIn("Let me think", note)
        self.assertNotIn("```", note)
        self.assertIn("### Summary", note)
        self.assertNotIn("\n## Summary", note)

    def test_malformed_output_is_rejected(self):
        sb = self.sb
        sb.add_audio("C19_20261210_091500.wav")
        self.assertRc(sb.run(MOCK_OLLAMA_MODE="malformed"), 1)
        self.assertIn("malformed output", sb.log())
        self.assertIsNone(sb.note())

    def test_ollama_timeout(self):
        sb = self.sb
        sb.config(OLLAMA_TIMEOUT_SEC=1, OLLAMA_RETRIES=1)
        sb.add_audio("C19_20261210_091500.wav")
        t0 = time.time()
        self.assertRc(sb.run(MOCK_OLLAMA_MODE="hang"), 1)
        self.assertLess(time.time() - t0, 20)
        self.assertIn("timed out after 1s", sb.log())

    def test_long_transcript_is_chunked(self):
        sb = self.sb
        sb.config(OLLAMA_MAX_CHARS=12000)
        sb.env_extra["MOCK_MW_TRANSCRIPT"] = fx("transcript_long.txt")
        sb.add_audio("C19_20261210_091500.wav")
        self.assertRc(sb.run(), 0)
        self.assertEqual(len(sb.calls("ollama")), 3)
        note = sb.note()
        for i in (1, 2, 3):
            self.assertIn("### Part %d of 3" % i, note)
        self.assertIn("#### Action Items", note)
        self.assertIn("سأرسل التقرير المالي يوم الخميس", note)
        self.assertIn("- Part: 2 of 3", sb.prompts()[1])
        for p in sb.prompts():
            self.assertLessEqual(len(p.split("<<<TRANSCRIPT")[1].encode()), 12000 + 200)


# --------------------------------------------------------------------------
class T05_EnginesAndAB(Base):
    def test_parakeet_is_blocked(self):
        sb = self.sb
        sb.config(MW_MODEL_QWEN3="parakeet-tdt-0.6b-v3")
        sb.add_audio("C19_20261210_091500.wav")
        r = sb.run()
        self.assertRc(r, 78)
        self.assertIn("Parakeet is blocked", r.stderr)
        self.assertEqual(sb.calls("mw"), [])
        self.assertEqual(sb.files(sb.inbox), ["C19_20261210_091500.wav"])

    def test_parakeet_engine_value_blocked(self):
        self.sb.config(ASR_ENGINE="parakeet")
        r = self.sb.run()
        self.assertRc(r, 78)

    def test_persist_in_base_args_rejected(self):
        self.sb.config(MW_BASE_ARGS="--speakers --persist")
        self.assertRc(self.sb.run(), 78)

    def test_qwen3_switch(self):
        sb = self.sb
        sb.config(ASR_ENGINE="qwen3")
        sb.add_audio("C19_20261210_091500.wav")
        self.assertRc(sb.run(), 0)
        a = sb.calls("mw")[0]
        self.assertEqual(a[a.index("--model") + 1], "qwen3-asr")
        self.assertIn("--persist", a)
        self.assertIn("mw/qwen3 (qwen3-asr)", sb.note())

    def test_ab_mode_runs_both_and_persists_only_primary(self):
        sb = self.sb
        sb.config(ASR_AB_TEST=1)
        sb.add_audio("C19_20261210_091500.wav")
        self.assertRc(sb.run(), 0)
        mw = sb.calls("mw")
        self.assertEqual(len(mw), 2)
        self.assertEqual(mw[0][mw[0].index("--model") + 1], "whisperkit-large-v3-turbo")
        self.assertIn("--persist", mw[0])
        self.assertEqual(mw[1][mw[1].index("--model") + 1], "qwen3-asr")
        self.assertNotIn("--persist", mw[1], "B side must never persist")
        abdir = os.path.join(sb.state, "ab-tests")
        rows = _read(os.path.join(abdir, "ab-results.tsv"), encoding="utf-8").splitlines()
        self.assertEqual(len(rows), 2)
        cols = rows[1].split("\t")
        self.assertEqual(cols[3:6], ["whisperkit", "qwen3", "0"])
        self.assertEqual(cols[9:11], ["yes", "yes"])
        txts = [f for f in sb.files(abdir) if f.endswith(".txt")]
        self.assertEqual(len(txts), 2)
        self.assertEqual(sb.note().count("<!-- sb-id:"), 1, "B side does not create a second entry")

    def test_ab_secondary_failure_is_non_fatal(self):
        sb = self.sb
        sb.config(ASR_AB_TEST=1)
        sb.add_audio("C19_20261210_091500.wav")
        self.assertRc(sb.run(MOCK_MW_FAIL_MODEL="qwen3-asr"), 0)
        self.assertIsNotNone(sb.note())
        rows = _read(os.path.join(sb.state, "ab-tests", "ab-results.tsv")).splitlines()
        self.assertEqual(rows[1].split("\t")[5], "2")

    def test_bilingual_tag_routes_to_qwen3(self):
        sb = self.sb
        sb.config(ASR_BILINGUAL_ENGINE="qwen3")
        sb.add_audio("Halaqa_ar_20261210_190000.wav")
        sb.add_audio("Arabic Class/C19_20261210_200000.wav")
        sb.add_audio("C19_20261210_091500.wav")
        self.assertRc(sb.run(), 0)
        models = {c[-1].rsplit("/", 1)[-1]: c[c.index("--model") + 1] for c in sb.calls("mw")}
        self.assertEqual(models["Halaqa_ar_20261210_190000.wav"], "qwen3-asr")
        self.assertEqual(models["C19_20261210_200000.wav"], "qwen3-asr", "folder tag honoured")
        self.assertEqual(models["C19_20261210_091500.wav"], "whisperkit-large-v3-turbo")

    def test_mw_output_flag_mode(self):
        sb = self.sb
        sb.config(MW_OUTPUT_FLAG="--output")
        sb.add_audio("C19_20261210_091500.wav")
        self.assertRc(sb.run(), 0)
        a = sb.calls("mw")[0]
        self.assertIn("--output", a)
        self.assertIn("وعليكم السلام", sb.note())


# --------------------------------------------------------------------------
class T06_RuntimeSafety(Base):
    def test_live_lock_prevents_overlap(self):
        sb = self.sb
        lock = os.path.join(sb.state, "run.lock")
        os.makedirs(lock)
        _write(os.path.join(lock, "pid"), "w", data=str(os.getpid()))
        sb.add_audio("C19_20261210_091500.wav")
        self.assertRc(sb.run(), 0)
        self.assertEqual(sb.calls("mw"), [])
        self.assertIn("another run is active", sb.log())
        self.assertTrue(os.path.isdir(lock), "foreign lock left alone")

    def test_stale_lock_is_recovered(self):
        sb = self.sb
        lock = os.path.join(sb.state, "run.lock")
        os.makedirs(lock)
        _write(os.path.join(lock, "pid"), "w", data="999999")
        sb.add_audio("C19_20261210_091500.wav")
        self.assertRc(sb.run(), 0)
        self.assertIn("removing stale lock", sb.log())
        self.assertIsNotNone(sb.note())

    def test_concurrent_runs_process_each_file_once(self):
        sb = self.sb
        for i in range(3):
            sb.add_audio("C19_20261210_09%02d00.wav" % i, content=("rec%d" % i).encode())
        procs = []
        for _ in range(3):
            e = {"PATH": MOCKS + ":" + os.environ["PATH"], "HOME": sb.home, "SB_HOME": sb.sb_home,
                 "SB_CONFIG": sb.conf_path, "MOCK_LOG_DIR": sb.mocklog}
            e.update(sb.env_extra)
            procs.append(subprocess.Popen([BASH, SCRIPT, "--once"], env=e,
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        for p in procs:
            p.wait(timeout=60)
        self.assertEqual(len(sb.calls("mw")), 3)
        self.assertEqual(sb.note().count("<!-- sb-id:"), 3)

    def test_share_not_mounted_is_a_quiet_noop(self):
        sb = self.sb
        sb.config(REQUIRE_MOUNT=1, AUTO_MOUNT=1, SMB_MOUNT="/Volumes/Audio-Pipeline")
        r = sb.run()
        self.assertRc(r, 0)
        self.assertIn("not mounted; nothing to do", sb.log())
        osa = sb.calls("osascript")
        self.assertTrue(any('mount volume "smb://KhanServer.local/Audio-Pipeline"' in x for c in osa for x in c),
                        "AUTO_MOUNT asks Finder to mount the share")

    def test_mount_point_resolved_from_mount_table(self):
        sb = self.sb
        sb.config(REQUIRE_MOUNT=1, AUTO_MOUNT=0, SMB_MOUNT="/Volumes/Audio-Pipeline",
                  UGOS_EXPORT_DIR="/Volumes/Audio-Pipeline/06-Knowledge-Base-TXT")
        table = os.path.join(sb.root, "mount table.txt")
        _write(table, "w", data="//khanfahad@KhanServer.local/Audio-Pipeline on %s (smbfs, nodev, nosuid, mounted by khanfahad)\n" % sb.share)
        sb.add_audio("C19_20261210_091500.wav")
        self.assertRc(sb.run(MOCK_MOUNT_OUTPUT=table), 0)
        self.assertIsNotNone(sb.note())
        self.assertEqual(len(sb.files(sb.ugos)), 1, "UGOS dir re-homed to the real mount point")

    def test_missing_vault_fails_safe(self):
        sb = self.sb
        sb.config(OBSIDIAN_VOICE_LOG_DIR=os.path.join(sb.root, "No Vault", "Voice Log"))
        sb.add_audio("C19_20261210_091500.wav")
        self.assertRc(sb.run(), 1)
        self.assertFalse(os.path.exists(os.path.join(sb.root, "No Vault")), "never invents a vault")
        self.assertEqual(sb.files(sb.processing), ["C19_20261210_091500.wav"])

    def test_max_files_per_run(self):
        sb = self.sb
        sb.config(MAX_FILES_PER_RUN=1)
        sb.add_audio("C19_20261210_090000.wav", content=b"a")
        sb.add_audio("C19_20261210_100000.wav", content=b"b")
        self.assertRc(sb.run(), 0)
        self.assertEqual(len(sb.calls("mw")), 1)
        self.assertEqual(len(sb.files(sb.inbox)), 1)

    def test_usb_offload_copies_once_and_respects_clinical(self):
        sb = self.sb
        usb = os.path.join(sb.root, "Volumes", "C19")
        sb.add_audio("RECORD/C19_20261210_091500.wav", base=usb)
        sb.add_audio("RECORD/Clinical/C19_20261210_101500.wav", base=usb)
        sb.config(USB_OFFLOAD_ENABLED=1, USB_RECORDER_VOLUME=usb, USB_RECORDER_SUBDIR="RECORD")
        self.assertRc(sb.run(), 0)
        self.assertIsNotNone(sb.note())
        self.assertEqual(sb.files(sb.hold), ["Clinical/C19_20261210_101500.wav"])
        self.assertEqual(len(sb.files(usb)), 2, "recorder untouched by default")
        self.assertRc(sb.run(), 0)
        self.assertEqual(len(sb.calls("mw")), 1, "already-offloaded files are not re-copied")

    def test_bad_config_values_rejected(self):
        self.sb.config(MAX_JOB_ATTEMPTS="three")
        r = self.sb.run()
        self.assertRc(r, 78)
        self.assertIn("MAX_JOB_ATTEMPTS must be a non-negative integer", r.stderr)

    def test_doctor(self):
        r = self.sb.run("--doctor")
        self.assertRc(r, 0)
        self.assertIn("[ OK ] configuration valid", r.stdout)
        self.assertIn("[ OK ] ollama model 'secondbrain-summarizer' present", r.stdout)


# --------------------------------------------------------------------------
class T07_InstallUninstall(Base):
    def _env(self, **kw):
        e = {"PATH": MOCKS + ":" + os.environ["PATH"], "HOME": self.sb.home,
             "MOCK_LOG_DIR": self.sb.mocklog, "SB_ALLOW_ROOT": "1"}
        e.update(kw)
        return e

    def _install(self, *args):
        return subprocess.run([BASH, os.path.join(ROOT, "install.sh")] + list(args), env=self._env(),
                              capture_output=True, text=True, timeout=120)

    def test_install_renders_valid_plist_and_bootstraps(self):
        sb = self.sb
        shutil.rmtree(sb.sb_home)
        r = self._install()
        self.assertRc(r, 0)
        plist_path = os.path.join(sb.home, "Library", "LaunchAgents", "com.khanfahad.secondbrain-voice.plist")
        pl = plistlib.loads(_read(plist_path, "rb"))
        self.assertEqual(pl["Label"], "com.khanfahad.secondbrain-voice")
        self.assertIs(pl["StartOnMount"], True)
        self.assertEqual(pl["StartInterval"], 300)
        self.assertIs(pl["RunAtLoad"], True)
        self.assertEqual(pl["LimitLoadToSessionType"], "Aqua")
        self.assertEqual(pl["ProgramArguments"][0], "/bin/bash")
        script = pl["ProgramArguments"][1]
        self.assertTrue(os.path.isfile(script) and os.access(script, os.X_OK))
        self.assertIn("/opt/homebrew/bin", pl["EnvironmentVariables"]["PATH"])
        self.assertTrue(os.path.isfile(pl["EnvironmentVariables"]["SB_CONFIG"]))
        self.assertTrue(os.path.isfile(os.path.join(sb.sb_home, "prompts", "summarize.prompt.md")))
        lc = sb.calls("launchctl")
        self.assertIn(["bootstrap", "gui/%d" % os.getuid(), plist_path], lc)
        self.assertTrue(any(c[0] == "bootout" for c in lc))
        self.assertTrue(any(c[:2] == ["create", "secondbrain-summarizer"] for c in sb.calls("ollama")))
        self.assertEqual(len(sb.calls("plutil")), 1)

        # The rendered job runs exactly as launchd would: no share -> clean no-op.
        env = dict(pl["EnvironmentVariables"]); env["HOME"] = sb.home
        env["PATH"] = MOCKS + ":" + env["PATH"] + ":" + os.environ["PATH"]; env["MOCK_LOG_DIR"] = sb.mocklog
        rr = subprocess.run([BASH] + pl["ProgramArguments"][1:], env=env, capture_output=True, text=True,
                            cwd=pl["WorkingDirectory"], timeout=60)
        self.assertEqual(rr.returncode, 0, rr.stderr)

    def test_reinstall_preserves_config_and_honours_interval(self):
        sb = self.sb
        shutil.rmtree(sb.sb_home)
        self.assertRc(self._install(), 0)
        conf = os.path.join(sb.sb_home, "secondbrain.conf")
        _write(conf, "a", data='\nSPEAKER_ME="Fahad K"\n')
        r = self._install("--interval", "600", "--skip-ollama")
        self.assertRc(r, 0)
        self.assertIn('SPEAKER_ME="Fahad K"', _read(conf))
        self.assertTrue(os.path.isfile(conf + ".new"))
        pl = plistlib.loads(_read(os.path.join(sb.home, "Library", "LaunchAgents",
                                             "com.khanfahad.secondbrain-voice.plist"), "rb"))
        self.assertEqual(pl["StartInterval"], 600)

    def test_install_rejects_bad_interval_and_non_macos(self):
        self.assertNotEqual(self._install("--interval", "5").returncode, 0)
        r = subprocess.run([BASH, os.path.join(ROOT, "install.sh")], capture_output=True, text=True,
                           env={"PATH": os.environ["PATH"], "HOME": self.sb.home, "SB_ALLOW_ROOT": "1"})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("this installer is for macOS", r.stderr)

    def test_uninstall_keeps_data_unless_purge(self):
        sb = self.sb
        shutil.rmtree(sb.sb_home)
        self.assertRc(self._install(), 0)
        plist_path = os.path.join(sb.home, "Library", "LaunchAgents", "com.khanfahad.secondbrain-voice.plist")
        un = os.path.join(sb.sb_home, "uninstall.sh")
        r = subprocess.run([BASH, un], env=self._env(), capture_output=True, text=True)
        self.assertRc(r, 0)
        self.assertFalse(os.path.exists(plist_path))
        self.assertFalse(os.path.exists(os.path.join(sb.sb_home, "bin")))
        self.assertTrue(os.path.isfile(os.path.join(sb.sb_home, "secondbrain.conf")))
        self.assertTrue(any(c[0] == "bootout" for c in sb.calls("launchctl")))
        self.assertTrue(os.path.isdir(sb.share), "NAS untouched")
        r = subprocess.run([BASH, os.path.join(ROOT, "uninstall.sh"), "--purge"], env=self._env(),
                           capture_output=True, text=True)
        self.assertRc(r, 0)
        self.assertFalse(os.path.exists(sb.sb_home))
        self.assertTrue(os.path.isdir(sb.vault), "vault untouched")

    def test_uninstall_refuses_dangerous_paths(self):
        r = subprocess.run([BASH, os.path.join(ROOT, "uninstall.sh")], env=self._env(SB_HOME=self.sb.home),
                           capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertTrue(os.path.isdir(self.sb.home))


if __name__ == "__main__":
    unittest.main(verbosity=2)
