"""V1 config import: validates, copies into the vault, never touches the originals."""

from __future__ import annotations

import hashlib
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from kanban_core.cli import main
from kanban_core.config import DEFAULT_V1_DIR, Settings
from kanban_core.phi import PHIScanner
from kanban_core.v1_import import import_v1
from obsidian.vault import VaultLayout
from tests.conftest import Env

BUNDLE = Path(__file__).parents[1]

V1 = {
    "voice-profile.md": "# Voice\n\nWarm, brief, plain words. Sign off with first name.\n",
    "response-patterns.md": "# Patterns\n\n## Scheduling\nOffer two times.\n",
    "triage-rules.md": "# Triage\n\n- Board mail is urgent\n",
    "CLAUDE.md": "# Notes for the assistant\n\nDrafts only.\n",
}


def _make_v1(folder: Path, files: dict[str, str] | None = None) -> dict[str, tuple[str, int]]:
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in (files or V1).items():
        (folder / name).write_text(text, encoding="utf-8")
        os.chmod(folder / name, 0o444)  # read-only, like an archived original
    return _fingerprint(folder)


def _fingerprint(folder: Path) -> dict[str, tuple[str, int]]:
    return {
        p.name: (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
        for p in folder.iterdir()
    }


def test_imports_all_four_and_leaves_originals_untouched(env: Env) -> None:
    src = env.root / "AI Workflow"  # the space in the default folder name matters
    before = _fingerprint(src) if src.exists() else _make_v1(src)
    report = import_v1(src, env.layout)
    assert report.ok
    assert [f.status for f in report.files] == ["imported"] * 4
    assert _fingerprint(src) == before
    assert all(stat.S_IMODE((src / n).stat().st_mode) == 0o444 for n in V1)

    vp = env.layout.voice_profile.read_text()
    assert vp.startswith("---\ntype: v1-import\nsource_file: voice-profile.md\n")
    assert V1["voice-profile.md"] in vp
    sha = hashlib.sha256(V1["voice-profile.md"].encode()).hexdigest()
    assert f"source_sha256: {sha}" in vp
    assert (env.layout.v1_dir / "triage-rules.md").exists()
    assert (env.layout.v1_dir / "CLAUDE.md").exists()


def test_rerun_is_idempotent_and_never_overwrites_without_force(env: Env) -> None:
    src = env.root / "v1"
    _make_v1(src)
    import_v1(src, env.layout)
    again = import_v1(src, env.layout)
    assert [f.status for f in again.files] == ["unchanged"] * 4

    # You tuned the vault copy; then the V1 original changes too.
    env.layout.voice_profile.write_text("my tuned copy\n")
    os.chmod(src / "voice-profile.md", 0o644)
    (src / "voice-profile.md").write_text("# Voice v2\n")
    r = import_v1(src, env.layout)
    vp = next(f for f in r.files if f.name == "voice-profile.md")
    assert vp.status == "wrote_new"
    assert env.layout.voice_profile.read_text() == "my tuned copy\n"
    assert "# Voice v2" in (env.layout.system / "voice-profile.md.new").read_text()

    r = import_v1(src, env.layout, force=True)
    assert "# Voice v2" in env.layout.voice_profile.read_text()


def test_missing_and_invalid_files(env: Env) -> None:
    src = env.root / "v1"
    src.mkdir()
    (src / "voice-profile.md").write_bytes(b"")
    (src / "response-patterns.md").write_bytes(b"\x00\x01binary")
    (src / "triage-rules.md").write_bytes("caf\xe9".encode("latin-1"))
    r = import_v1(src, env.layout)
    statuses = {f.name: f.status for f in r.files}
    assert statuses == {
        "voice-profile.md": "invalid",
        "response-patterns.md": "invalid",
        "triage-rules.md": "invalid",
        "CLAUDE.md": "missing",
    }
    assert not r.ok
    assert not env.layout.voice_profile.exists()
    assert not import_v1(env.root / "does-not-exist", env.layout).ok


def test_dry_run_writes_nothing(env: Env) -> None:
    src = env.root / "v1"
    _make_v1(src)
    r = import_v1(src, env.layout, dry_run=True)
    assert [f.status for f in r.files] == ["would_import"] * 4
    assert not env.layout.voice_profile.exists()


def test_warns_about_clinical_words_and_missing_headings(env: Env) -> None:
    src = env.root / "v1"
    _make_v1(src, {"voice-profile.md": "Plain text, mentions session notes once.\n"})
    r = import_v1(src, env.layout, scanner=PHIScanner())
    (vp,) = [f for f in r.files if f.name == "voice-profile.md"]
    assert vp.status == "imported"
    assert any("headings" in w for w in vp.warnings)
    assert any("PHI" in w for w in vp.warnings)


def test_crlf_original_is_recognised_as_unchanged(env: Env) -> None:
    src = env.root / "v1"
    src.mkdir()
    (src / "voice-profile.md").write_bytes(b"# Voice\r\n\r\nBrief.\r\n")
    import_v1(src, env.layout)
    r = import_v1(src, env.layout)
    assert r.files[0].status == "unchanged"


def test_default_folder_is_the_documented_one() -> None:
    assert Path("~/Documents/AI Workflow") == DEFAULT_V1_DIR
    assert Settings().v1_config_dir == Path("~/Documents/AI Workflow").expanduser()


def test_cli_and_script_entry_points(env: Env, capsys: pytest.CaptureFixture[str]) -> None:
    src = env.root / "v1"
    before = _make_v1(src)
    s = env.settings(v1_config_dir=src)
    assert main(["--import-v1"], settings=s) == 0
    assert "[imported] voice-profile.md" in capsys.readouterr().out
    assert _fingerprint(src) == before

    vault2 = env.root / "vault2"
    vault2.mkdir()
    out = subprocess.run(
        [
            sys.executable,
            "scripts/import_v1_configs.py",
            "--source",
            str(src),
            "--vault",
            str(vault2),
            "--dry-run",
        ],
        cwd=BUNDLE,
        capture_output=True,
        text=True,
        env={**os.environ, "KANBAN_ENV_FILE": str(env.root / "none.env")},
    )
    assert out.returncode == 0, out.stderr
    assert "[would_import] CLAUDE.md" in out.stdout
    assert not VaultLayout(vault2).voice_profile.exists()
    assert _fingerprint(src) == before
