"""Operations: CLI modes, doctor, LaunchAgent plists, install scripts, .env.example and
a scan proving the repo holds no secrets, personal addresses or personal paths."""

from __future__ import annotations

import plistlib
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from kanban_core.cli import main
from kanban_core.config import Settings, load_settings
from kanban_core.doctor import run_doctor
from scripts.render_plists import main as render_main
from tests.conftest import CANARY, Env, clinical_item, make_item

BUNDLE = Path(__file__).parents[1]


def _ollama_ok(
    url: str, payload: dict[str, Any] | None, headers: dict[str, str], timeout: float
) -> dict[str, Any]:
    return {"models": [{"name": "local-test-model"}]}


def test_doctor_reports_ok_on_a_good_setup(env: Env, capsys: pytest.CaptureFixture[str]) -> None:
    report = run_doctor(env.settings(), llm_transport=_ollama_ok)
    text = report.render()
    assert not report.failed, text
    assert "Ollama reachable; model pulled" in text
    assert "test-only" not in text  # never prints secrets


def test_doctor_fails_on_dangerous_config(env: Env) -> None:
    bad = env.settings(
        telegram_family_bot_token=env.settings().telegram_work_bot_token,
        clinical_egress_flags=("CLINICAL_ALLOW_CLOUD",),
        action_signing_key="short",
        ollama_url="http://192.0.2.9:11434",
    )
    report = run_doctor(bad, llm_transport=_ollama_ok)
    text = report.render()
    assert report.failed
    for needle in ("family", "CLINICAL_ALLOW_CLOUD", "ACTION_SIGNING_KEY", "loopback"):
        assert needle in text, needle


def test_cli_dry_run_writes_and_sends_nothing(env: Env) -> None:
    from kanban_core.app import Overrides

    env.drop(make_item("d1"), clinical_item("d2"))
    vault_before = env.vault_bytes()
    ov = Overrides(local_llm=env.local, cloud_llm=env.cloud, telegram_transport=env.telegram)
    s = env.settings()
    assert main(["--dry-run"], settings=s, overrides=ov) == 0
    assert env.vault_bytes() == vault_before
    assert env.telegram.requests == []
    assert len(list(env.inbox.glob("*.json"))) == 2  # nothing consumed
    assert not (env.state_dir / "proposals").exists() or not any(
        (env.state_dir / "proposals").iterdir()
    )
    assert not (env.state_dir / "clinical-hold" / f"{clinical_item('d2').ref}.json").exists()


def test_cli_run_once_then_nothing_new(env: Env, capsys: pytest.CaptureFixture[str]) -> None:
    from kanban_core.app import Overrides

    env.drop(make_item("r1"))
    ov = Overrides(local_llm=env.local, cloud_llm=env.cloud, telegram_transport=env.telegram)
    assert main(["--run-once"], settings=env.settings(), overrides=ov) == 0
    assert "proposed=1" in capsys.readouterr().out
    assert main(["--run-once"], settings=env.settings(), overrides=ov) == 0
    assert "seen=0" in capsys.readouterr().out
    assert len(env.telegram.sent()) == 1


def test_cli_init_vault_never_overwrites(env: Env, capsys: pytest.CaptureFixture[str]) -> None:
    env.layout.priority_rules.write_text("my edits\n")
    assert main(["--init-vault"], settings=env.settings()) == 0
    assert env.layout.priority_rules.read_text() == "my edits\n"


def test_cli_requires_one_mode() -> None:
    with pytest.raises(SystemExit):
        main([])
    with pytest.raises(SystemExit):
        main(["--dry-run", "--run-once"])


def test_settings_from_env_file(tmp_path: Path) -> None:
    f = tmp_path / ".env"
    f.write_text(
        "VAULT_PATH=~/Vault\nCALIBRATION_MODE=0\nGRADUATION_THRESHOLD=7\n"
        "CLINICAL_ALLOW_NETWORK=1\nTELEGRAM_ALLOWED_USER_ID=12345\nCLOUD_PROVIDER=none\n"
    )
    s = load_settings(env={}, env_file=f)
    assert s.vault_path == Path("~/Vault").expanduser()
    assert s.calibration_mode is False and s.graduation_threshold == 7
    assert s.clinical_egress_flags == ("CLINICAL_ALLOW_NETWORK",)
    assert s.telegram_allowed_user_id == 12345
    assert not s.cloud_configured
    assert "test" not in repr(load_settings(env={"ANTHROPIC_API_KEY": "test-secret"}))
    with pytest.raises(ValueError):
        Settings(graduation_threshold=0)


def test_env_example_lists_every_setting() -> None:
    example = (BUNDLE / ".env.example").read_text()
    keys = set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]+)=", example, re.MULTILINE))
    code = (BUNDLE / "kanban_core" / "config.py").read_text()
    used = set(re.findall(r'"([A-Z][A-Z0-9_]{3,})"', code)) - {"KANBAN_BUNDLE_ROOT"}
    used.discard("KANBAN_ENV_FILE")
    assert used <= keys, used - keys
    # Every value in the example is empty or a harmless default.
    for line in example.splitlines():
        if line.startswith(("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "TELEGRAM_", "ACTION_SIGNING")):
            k, _, v = line.partition("=")
            assert v.strip() == "" or k == "ACTION_TOKEN_TTL_S", line


# ------------------------------------------------------------------ launchd
def _render(tmp_path: Path, **extra: str) -> list[Path]:
    args = [
        "--out",
        str(tmp_path / "out"),
        "--python",
        "/Users/someone/Library/Application Support/KanbanAgents/venv/bin/python",
        "--app-dir",
        "/Users/someone/Library/Application Support/KanbanAgents/app",
        "--env-file",
        "/Users/someone/Library/Application Support/KanbanAgents/.env",
        "--log-dir",
        "/Users/someone/Library/Logs/R&D Agents",
    ]
    for k, v in extra.items():
        args += [f"--{k.replace('_', '-')}", v]
    assert render_main(args) == 0
    return sorted((tmp_path / "out").glob("*.plist"))


def test_plists_render_and_parse(tmp_path: Path) -> None:
    paths = _render(tmp_path)
    names = [p.name for p in paths]
    assert names == [
        "com.local.kanban-agents.bot.plist",
        "com.local.kanban-agents.synthesize.plist",
        "com.local.kanban-agents.triage.plist",
    ]
    data = {p.name.split(".")[-2]: plistlib.loads(p.read_bytes()) for p in paths}
    tri = data["triage"]
    assert tri["StartInterval"] == 3600 and tri["LimitLoadToSessionType"] == "Aqua"
    assert tri["ProgramArguments"][0].endswith("/venv/bin/python")
    assert "/bin/bash" not in " ".join(tri["ProgramArguments"])
    assert tri["ProgramArguments"][1:] == ["-m", "kanban_core.cli", "--run-once"]
    assert tri["StandardOutPath"] == "/Users/someone/Library/Logs/R&D Agents/triage.out.log"
    assert data["bot"]["KeepAlive"] and "--bot" in data["bot"]["ProgramArguments"]
    syn = data["synthesize"]
    assert syn["StartCalendarInterval"] == {"Weekday": 0, "Hour": 18, "Minute": 0}
    assert "--synthesize-rules" in syn["ProgramArguments"]
    for d in data.values():
        assert d["EnvironmentVariables"]["KANBAN_ENV_FILE"].endswith("/.env")


@pytest.mark.skipif(shutil.which("xmllint") is None, reason="xmllint not installed")
def test_plists_pass_xmllint(tmp_path: Path) -> None:
    for p in _render(tmp_path):
        r = subprocess.run(["xmllint", "--noout", str(p)], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr


def test_plist_render_rejects_bad_input(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        _render(tmp_path, interval="abc")
    out = tmp_path / "o2"
    base = ["--out", str(out), "--python", "p", "--app-dir", "a", "--env-file", "e"]
    assert render_main([*base, "--log-dir", "l", "--interval", "60"]) == 2
    assert render_main([*base, "--log-dir", "l", "--label-prefix", "bad prefix!"]) == 2


@pytest.mark.parametrize("script", ["install.sh", "uninstall.sh", "bin/kanban-agent"])
def test_shell_scripts_parse(script: str) -> None:
    r = subprocess.run(["bash", "-n", str(BUNDLE / script)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_uninstall_guards_every_rm() -> None:
    for script in ("install.sh", "uninstall.sh"):
        for line in (BUNDLE / script).read_text().splitlines():
            if re.search(r"\brm -", line):
                targets = re.findall(r'"([^"]+)"', line)
                assert targets and all(":?}" in t for t in targets), line


def test_install_refuses_non_macos() -> None:
    if sys.platform == "darwin":
        pytest.skip("only meaningful off macOS")
    r = subprocess.run(["bash", str(BUNDLE / "install.sh")], capture_output=True, text=True)
    assert r.returncode != 0 and "macOS" in r.stderr


# --------------------------------------------------------------- hygiene
TEXT_SUFFIXES = {".py", ".md", ".sh", ".toml", ".txt", ".template", ".example", ".json", ""}
SECRET_PATTERNS = {
    "anthropic key": re.compile(r"sk-ant-[A-Za-z0-9_-]{10,}"),
    "openai-style key": re.compile(r"\bsk-[A-Za-z0-9]{20,}"),
    "google api key": re.compile(r"AIza[0-9A-Za-z_-]{30,}"),
    "telegram token": re.compile(r"\b\d{8,10}:AA[0-9A-Za-z_-]{30,}"),
    "private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "github token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"),
}
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+\.)+[A-Za-z]{2,}")
ALLOWED_EMAIL_DOMAINS = re.compile(r"(^|\.)(example|test|invalid|localhost)(\.[a-z]+)?$")


def _bundle_files() -> list[Path]:
    skip = {".venv", "__pycache__", ".mypy_cache", ".ruff_cache", ".pytest_cache"}
    out = []
    for p in BUNDLE.rglob("*"):
        if (
            p.is_file()
            and not (set(p.parts) & skip)
            and p.name != ".env"
            and (p.suffix in TEXT_SUFFIXES or p.name.endswith(".plist.template"))
        ):
            out.append(p)
    return out


def test_repo_has_no_secrets_emails_or_personal_paths() -> None:
    problems = []
    for path in _bundle_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        rel = path.relative_to(BUNDLE)
        for label, pat in SECRET_PATTERNS.items():
            if pat.search(text):
                problems.append(f"{rel}: {label}")
        for m in EMAIL.finditer(text):
            domain = m.group(0).split("@", 1)[1].lower()
            if not ALLOWED_EMAIL_DOMAINS.search(domain) and domain not in {"anthropic.com"}:
                problems.append(f"{rel}: email {m.group(0)}")
        for m in re.finditer(r"/Users/([A-Za-z0-9._-]+)", text):
            if m.group(1) not in {"someone", "you", "USER", "Shared"}:
                problems.append(f"{rel}: personal path /Users/{m.group(1)}")
    assert not problems, "\n".join(problems)


def test_synthetic_canary_only_in_tests() -> None:
    hits = [p for p in _bundle_files() if CANARY in p.read_text(errors="replace")]
    assert all("tests" in p.parts for p in hits)


def test_gitignore_keeps_env_and_state_out() -> None:
    gi = (BUNDLE / ".gitignore").read_text().splitlines()
    assert ".env" in gi and any(line.startswith("state") for line in gi)
