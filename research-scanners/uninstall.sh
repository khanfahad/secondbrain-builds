#!/bin/bash
# =============================================================================
# uninstall.sh: remove Research Scanners LaunchAgents and program files.
#
#   ./uninstall.sh          unload all jobs, remove plists, program files and venv
#                           (keeps .env, config/, state/ and logs)
#   ./uninstall.sh --purge  also delete .env, config, state database and logs
#
# Never touches your Obsidian vault, digests or Kanban handoff files.
# =============================================================================
set -euo pipefail
RS_HOME="${RS_HOME:-$HOME/Library/Application Support/ResearchScanners}"
LOG_DIR="${RS_LOG_DIR:-$HOME/Library/Logs/ResearchScanners}"
PREFIX="com.khanfahad.research-scanner"
PURGE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --purge) PURGE=1 ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 1 ;;
  esac
  shift
done
say() { printf '==> %s\n' "$*"; }

case "$RS_HOME" in ''|/|"$HOME"|"$HOME/") echo "refusing: RS_HOME='$RS_HOME'" >&2; exit 1 ;; esac
case "$LOG_DIR" in ''|/|"$HOME"|"$HOME/") echo "refusing: RS_LOG_DIR='$LOG_DIR'" >&2; exit 1 ;; esac

DOMAIN="gui/$(id -u)"
for j in cfps bot grants-weekly; do
  label="$PREFIX.$j"
  if launchctl bootout "$DOMAIN/$label" >/dev/null 2>&1; then say "Unloaded $label"; fi
  launchctl disable "$DOMAIN/$label" >/dev/null 2>&1 || true
  plist="$HOME/Library/LaunchAgents/$label.plist"
  if [ -f "$plist" ]; then rm -f "$plist"; say "Removed $plist"; fi
done

for d in core scanners outputs launchd docs .venv; do rm -rf "${RS_HOME:?}/$d"; done
rm -f "${RS_HOME:?}/cli.py" "${RS_HOME:?}/pyproject.toml" "${RS_HOME:?}/README.md" \
      "${RS_HOME:?}/.env.example" "${RS_HOME:?}/uninstall.sh"
say "Removed program files from $RS_HOME"

if [ "$PURGE" = 1 ]; then
  rm -rf "${RS_HOME:?}" "${LOG_DIR:?}"
  say "Purged .env, config, state and logs"
else
  say "Kept .env, config/ and state/ in $RS_HOME and logs in $LOG_DIR (use --purge to delete)"
fi
say "Done. Obsidian notes and Kanban handoffs were not touched."
