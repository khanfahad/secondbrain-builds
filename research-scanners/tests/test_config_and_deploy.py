"""Config sanity, secret hygiene, launchd templates and install scripts."""

from __future__ import annotations

import plistlib
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from core.config import load_grant_sources, load_journals, load_profile

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config"
LAUNCHD = sorted((ROOT / "launchd").glob("*.plist.template"))


def test_journals_twenty_unique_and_all_publishers() -> None:
    journals = load_journals(CONFIG)
    assert len(journals) == 20
    assert len({j["id"] for j in journals}) == 20
    pubs = {j["publisher"] for j in journals}
    assert {"APA", "Taylor & Francis", "Springer", "Wiley", "SAGE", "Elsevier"} <= pubs
    for j in journals:
        assert str(j["url"]).startswith("https://"), j["id"]


def test_grant_sources_cover_spec_and_templates_are_disabled() -> None:
    _, sources = load_grant_sources(CONFIG)
    ids = {s["id"] for s in sources}
    for need in (
        "grants_gov",
        "templeton_apply",
        "spencer_large",
        "apa_awards",
        "wellcome_deadlines",
        "qrdi_national_research_program",
        "hbku_sro_template",
    ):
        assert need in ids
    types = {s["type"] for s in sources}
    assert {"grants_gov_api", "rss", "html_page", "html_list", "html_table"} <= types
    for s in sources:
        if "REPLACE-WITH" in s["url"]:
            assert s.get("enabled") is False, s["id"]
    gg = next(s for s in sources if s["id"] == "grants_gov")
    assert gg["eligibilities"] == "99|25"  # unrestricted + "others" (international)


def test_profile_themes() -> None:
    p = load_profile(CONFIG)
    labels = " ".join(t.label.lower() for t in p.themes)
    for word in ("islamic", "clinical", "family", "psychometric", "higher"):
        assert word in labels


def test_no_secrets_committed() -> None:
    token_re = re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b")  # Telegram bot token shape
    for path in ROOT.rglob("*"):
        if path.is_dir() or any(p in path.parts for p in (".venv", "__pycache__", ".git")):
            continue
        if path.suffix in (".db", ".bin", ".pyc"):
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        assert not token_re.search(text), path
    env_example = (ROOT / ".env.example").read_text()
    for line in env_example.splitlines():
        if line.startswith(("TELEGRAM_BOT_TOKEN=", "TELEGRAM_ALLOWED_USER_ID=")):
            assert line.split("=", 1)[1].strip() == "", line
    gitignore = (ROOT / ".gitignore").read_text().splitlines()
    assert ".env" in gitignore
    assert not (ROOT / ".env").exists() or ".env" in gitignore


def _render(template: Path, home: str, py: str, logs: str, label: str) -> bytes:
    """Render a template with the exact sed escaping that install.sh uses."""
    fn = next(
        line
        for line in (ROOT / "install.sh").read_text().splitlines()
        if line.startswith("xml_sed_escape()")
    )
    script = (
        f"{fn}\n"
        'sed -e "s|__LABEL__|$(xml_sed_escape "$4")|g" '
        '-e "s|__PYTHON__|$(xml_sed_escape "$2")|g" '
        '-e "s|__RS_HOME__|$(xml_sed_escape "$1")|g" '
        '-e "s|__LOG_DIR__|$(xml_sed_escape "$3")|g" "$5"'
    )
    return subprocess.run(
        ["bash", "-c", script, "render", home, py, logs, label, str(template)],
        check=True,
        capture_output=True,
    ).stdout


@pytest.mark.parametrize("template", LAUNCHD, ids=lambda p: p.name)
def test_launchd_templates_render_to_valid_plists(template: Path) -> None:
    home = "/Users/khanfahad/Library/Application Support/Research & Scanners"
    py = f"{home}/.venv/bin/python"
    label = template.name.removesuffix(".plist.template")
    raw = _render(template, home, py, "/Users/khanfahad/Library/Logs/ResearchScanners", label)
    assert not re.search(rb"__[A-Z_]+__", raw)
    plist = plistlib.loads(raw)
    assert plist["Label"] == label
    args = plist["ProgramArguments"]
    assert args[0] == py and args[1] == f"{home}/cli.py"  # & survives escaping
    assert "/bin/bash" not in args and "/bin/sh" not in args
    assert plist["LimitLoadToSessionType"] == "Aqua"
    assert plist["EnvironmentVariables"]["TZ"] == "Asia/Qatar"
    if label.endswith(".cfps"):
        assert plist["StartCalendarInterval"] == {"Day": 1, "Hour": 9, "Minute": 0}
        assert args[-1] == "cfps"
    elif label.endswith(".grants-weekly"):
        assert set(plist["StartCalendarInterval"]) == {"Weekday", "Hour", "Minute"}
        assert args[-1] == "grants"
    elif label.endswith(".bot"):
        assert plist["KeepAlive"] is True and args[-1] == "serve-bot"


def test_raw_templates_are_well_formed_xml() -> None:
    import xml.dom.minidom

    for t in LAUNCHD:
        xml.dom.minidom.parseString(t.read_bytes())


@pytest.mark.parametrize("script", ["install.sh", "uninstall.sh"])
def test_shell_scripts_parse_and_are_executable(script: str) -> None:
    path = ROOT / script
    assert path.stat().st_mode & 0o111
    subprocess.run(["bash", "-n", str(path)], check=True)
    text = path.read_text()
    assert text.startswith("#!/usr/bin/env bash") or text.startswith("#!/bin/bash")
    assert "set -euo pipefail" in text
    if shutil.which("shellcheck"):
        subprocess.run(["shellcheck", "-S", "warning", str(path)], check=True)
