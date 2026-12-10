#!/bin/bash
# =============================================================================
# uninstall.sh: unload and remove the kanban-agents LaunchAgents.
#
#   ./uninstall.sh            unload agents, remove plists, code and venv;
#                             KEEP .env, state (proposals, clinical hold) and logs
#   ./uninstall.sh --purge    also delete .env, state and logs
# Your Obsidian vault is never touched.
# =============================================================================
set -euo pipefail
APP_HOME="${KA_HOME:-$HOME/Library/Application Support/KanbanAgents}"
LOG_DIR="${KA_LOG_DIR:-$HOME/Library/Logs/KanbanAgents}"
PREFIX="${KA_LABEL_PREFIX:-com.local.kanban-agents}"
AGENTS_DIR="$HOME/Library/LaunchAgents"
PURGE=0
[ "${1:-}" = "--purge" ] && PURGE=1

case "$APP_HOME" in "$HOME"/?*) ;; *) echo "KA_HOME must be inside your home folder" >&2; exit 1 ;; esac
case "$LOG_DIR" in "$HOME"/?*) ;; *) echo "KA_LOG_DIR must be inside your home folder" >&2; exit 1 ;; esac

for job in triage bot synthesize; do
  launchctl bootout "gui/$(id -u)/$PREFIX.$job" 2>/dev/null || true
  rm -f "${AGENTS_DIR:?}/${PREFIX:?}.${job:?}.plist"
done
rm -rf "${APP_HOME:?}/app" "${APP_HOME:?}/venv"
rm -f "${HOME:?}/.local/bin/kanban-agent"
if [ "$PURGE" = 1 ]; then
  rm -rf "${APP_HOME:?}" "${LOG_DIR:?}"
  echo "Removed kanban-agents, its .env, state and logs."
else
  echo "Removed agents and code. Kept $APP_HOME/.env and $APP_HOME/state (use --purge to delete)."
fi
