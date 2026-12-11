#!/usr/bin/env python3
"""Render the LaunchAgent templates in launchd/ and validate them with plistlib.

    python3 scripts/render_plists.py --out DIR --python PY --app-dir DIR --env-file FILE \
        --log-dir DIR [--label-prefix com.example.kanban-agents] [--interval 3600] \
        [--synth-weekday 0] [--synth-hour 18]

Values are XML-escaped, so paths with spaces or '&' are safe.
"""

from __future__ import annotations

import argparse
import plistlib
import re
import sys
from pathlib import Path
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parents[1]
TEMPLATES = sorted((HERE / "launchd").glob("kanban-agents.*.plist.template"))
DEFAULT_PREFIX = "com.local.kanban-agents"
PLACEHOLDER = re.compile(r"__[A-Z_]+__")
LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{2,100}$")


def render(template: str, values: dict[str, str]) -> str:
    out = template
    for key, val in values.items():
        out = out.replace(f"__{key}__", escape(val))
    leftover = PLACEHOLDER.findall(out)
    if leftover:
        raise ValueError(f"unfilled placeholders: {sorted(set(leftover))}")
    return out


def render_all(out_dir: Path, values: dict[str, str]) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for tpl in TEMPLATES:
        job = tpl.name.split(".")[1]
        text = render(tpl.read_text(encoding="utf-8"), values)
        data = plistlib.loads(text.encode("utf-8"))  # raises if not a valid plist
        expected = f"{values['LABEL_PREFIX']}.{job}"
        if data.get("Label") != expected:
            raise ValueError(f"{tpl.name}: Label {data.get('Label')!r} != {expected!r}")
        dest = out_dir / f"{expected}.plist"
        dest.write_text(text, encoding="utf-8")
        written.append(dest)
    return written


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--python", required=True)
    ap.add_argument("--app-dir", required=True)
    ap.add_argument("--env-file", required=True)
    ap.add_argument("--log-dir", required=True)
    ap.add_argument("--label-prefix", default=DEFAULT_PREFIX)
    ap.add_argument("--interval", type=int, default=3600)
    ap.add_argument("--synth-weekday", type=int, default=0, choices=range(0, 8))
    ap.add_argument("--synth-hour", type=int, default=18, choices=range(0, 24))
    a = ap.parse_args(argv)
    if not LABEL_RE.match(a.label_prefix):
        print(
            "error: --label-prefix must be reverse-DNS style (letters, digits, dots, dashes)",
            file=sys.stderr,
        )
        return 2
    if a.interval < 300:
        print("error: --interval must be >= 300 seconds", file=sys.stderr)
        return 2
    values = {
        "LABEL_PREFIX": a.label_prefix,
        "PYTHON": a.python,
        "APP_DIR": a.app_dir,
        "ENV_FILE": a.env_file,
        "LOG_DIR": a.log_dir,
        "INTERVAL": str(a.interval),
        "SYNTH_WEEKDAY": str(a.synth_weekday),
        "SYNTH_HOUR": str(a.synth_hour),
    }
    for path in render_all(a.out, values):
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
