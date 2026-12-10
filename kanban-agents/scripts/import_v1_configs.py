#!/usr/bin/env python3
"""Import V1 config files (voice-profile.md, triage-rules.md, response-patterns.md,
CLAUDE.md) into the vault's System/ folder. Originals are never modified.

    python3 scripts/import_v1_configs.py                 # source: V1_CONFIG_DIR
                                                         # (default ~/Documents/AI Workflow)
    python3 scripts/import_v1_configs.py --source DIR    # another folder
    python3 scripts/import_v1_configs.py --dry-run       # validate and show what would happen
    python3 scripts/import_v1_configs.py --force         # overwrite earlier imports
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kanban_core.config import load_settings
from kanban_core.phi import PHIScanner
from kanban_core.v1_import import import_v1
from obsidian.vault import VaultLayout


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--source", type=Path, help="folder holding the V1 files")
    ap.add_argument("--vault", type=Path, help="Obsidian vault (default: VAULT_PATH)")
    ap.add_argument("--env-file", type=Path, help=".env file to read settings from")
    ap.add_argument("--force", action="store_true", help="overwrite existing imported copies")
    ap.add_argument("--dry-run", action="store_true", help="validate only; write nothing")
    args = ap.parse_args(argv)

    settings = load_settings(env_file=args.env_file)
    vault = args.vault or settings.vault_path
    if vault is None:
        print("error: set VAULT_PATH or pass --vault", file=sys.stderr)
        return 2
    source = (args.source or settings.v1_config_dir).expanduser()
    report = import_v1(
        source,
        VaultLayout(vault.expanduser(), settings.kanban_board),
        force=args.force,
        dry_run=args.dry_run,
        scanner=PHIScanner(settings.clinical_keywords, settings.clinical_sender_domains),
    )
    print(report.render())
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
