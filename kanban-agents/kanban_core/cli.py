"""``kanban-agent`` command line.

kanban-agent --doctor              check config, Ollama, vault, Telegram settings
kanban-agent --init-vault          copy missing templates into the vault (never overwrites)
kanban-agent --dry-run             triage the inbox without writing or alerting
kanban-agent --run-once            one triage pass (what the hourly LaunchAgent runs)
kanban-agent --synthesize-rules    weekly: propose priority-rules.md changes for approval
kanban-agent --import-v1 [--source DIR] [--force]
kanban-agent --bot                 run the Telegram approval listener
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from kanban_core.app import App, Overrides, build_app
from kanban_core.config import Settings, load_settings
from kanban_core.doctor import run_doctor
from kanban_core.v1_import import import_v1
from obsidian.vault import VaultLayout, init_vault


def synthesize(app: App) -> int:
    from calibration.synthesis import build_proposal

    rules_text = app.rules.read_text()
    proposal = build_proposal(rules_text, app.decision_log.entries(), summarizer=app.local_llm)
    if proposal is None:
        print("synthesize-rules: no consistent override patterns; nothing to propose")
        return 0
    app.state.save_rule_proposal(proposal)
    print(
        f"synthesize-rules: proposal {proposal.proposal_id} with {len(proposal.changes)} change(s)"
    )
    print(proposal.diff)
    if app.notifier is not None:
        app.notifier.rule_diff(proposal)
        print("sent to Telegram for approval")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="kanban-agent",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--doctor", action="store_true")
    g.add_argument("--init-vault", action="store_true")
    g.add_argument("--dry-run", action="store_true")
    g.add_argument("--run-once", action="store_true")
    g.add_argument("--synthesize-rules", action="store_true")
    g.add_argument("--import-v1", action="store_true")
    g.add_argument("--bot", action="store_true")
    ap.add_argument("--env-file", type=Path, help="path to .env (default: KANBAN_ENV_FILE)")
    ap.add_argument("--source", type=Path, help="--import-v1: V1 folder (default V1_CONFIG_DIR)")
    ap.add_argument("--force", action="store_true", help="--import-v1: overwrite earlier imports")
    ap.add_argument("-v", "--verbose", action="store_true")
    return ap


def main(
    argv: list[str] | None = None,
    *,
    overrides: Overrides | None = None,
    settings: Settings | None = None,
) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    cfg = settings or load_settings(env_file=args.env_file)

    if args.doctor:
        report = run_doctor(
            cfg, **({"llm_transport": overrides.llm_transport} if overrides else {})
        )
        print(report.render())
        return 1 if report.failed else 0

    if cfg.vault_path is None:
        print("error: VAULT_PATH is not set", file=sys.stderr)
        return 2
    layout = VaultLayout(cfg.vault_path, cfg.kanban_board)

    if args.init_vault:
        created = init_vault(layout)
        print("created: " + (", ".join(created) if created else "nothing (all present)"))
        return 0

    if args.import_v1:
        from kanban_core.phi import PHIScanner

        imp = import_v1(
            (args.source or cfg.v1_config_dir).expanduser(),
            layout,
            force=args.force,
            scanner=PHIScanner(cfg.clinical_keywords, cfg.clinical_sender_domains),
        )
        print(imp.render())
        return 0 if imp.ok else 1

    app = build_app(cfg, overrides)
    if args.dry_run or args.run_once:
        summary = app.pipeline().run_once(dry_run=args.dry_run)
        print(summary.render())
        return 0
    if args.synthesize_rules:
        return synthesize(app)
    if args.bot:
        app.bot().poll_forever()
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
