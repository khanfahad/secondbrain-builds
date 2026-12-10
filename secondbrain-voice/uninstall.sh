#!/bin/bash
# =============================================================================
# uninstall.sh: remove the SecondBrain Voice Pipeline LaunchAgent + program.
#
#   ./uninstall.sh                 unload agent, remove plist + program files
#                                  (keeps config, logs, state, models)
#   ./uninstall.sh --purge         also delete config, state, logs, models
#   ./uninstall.sh --remove-ollama-model   also `ollama rm secondbrain-summarizer`
#
# Never touches the NAS share, recordings, or your Obsidian vault.
# =============================================================================
set -euo pipefail
LABEL="${SB_LABEL:-com.khanfahad.secondbrain-voice}"
SB_HOME="${SB_HOME:-$HOME/Library/Application Support/SecondBrainVoice}"
LOG_DIR="${SB_LOG_DIR:-$HOME/Library/Logs/SecondBrainVoice}"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
PURGE=0; RM_MODEL=0
while [ $# -gt 0 ]; do
  case "$1" in
    --purge) PURGE=1 ;;
    --remove-ollama-model) RM_MODEL=1 ;;
    -h|--help) sed -n '2,11p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 1 ;;
  esac; shift
done
say() { printf '==> %s\n' "$*"; }

# Refuse to operate on suspicious paths (empty, root, or the home folder itself).
case "$SB_HOME" in ''|/|"$HOME"|"$HOME/") echo "refusing: SB_HOME='$SB_HOME'" >&2; exit 1 ;; esac
case "$LOG_DIR" in ''|/|"$HOME"|"$HOME/") echo "refusing: SB_LOG_DIR='$LOG_DIR'" >&2; exit 1 ;; esac

DOMAIN="gui/$(id -u)"
if launchctl bootout "$DOMAIN/$LABEL" >/dev/null 2>&1; then say "Unloaded $LABEL"; else say "$LABEL was not loaded"; fi
launchctl disable "$DOMAIN/$LABEL" >/dev/null 2>&1 || true
if [ -f "$PLIST" ]; then rm -f "$PLIST"; say "Removed $PLIST"; fi

# No run can be active now; clear a possible stale lock.
rm -rf "${SB_HOME:?}/state/run.lock"
rm -rf "${SB_HOME:?}/bin" "${SB_HOME:?}/prompts" "${SB_HOME:?}/ollama"
rm -f "${SB_HOME:?}/uninstall.sh"
say "Removed program files from $SB_HOME"

if [ "$RM_MODEL" = 1 ] && command -v ollama >/dev/null 2>&1; then
  if ollama rm secondbrain-summarizer >/dev/null 2>&1; then say "Removed Ollama model secondbrain-summarizer"; fi
fi

if [ "$PURGE" = 1 ]; then
  rm -rf "${SB_HOME:?}" "${LOG_DIR:?}"
  say "Purged config, state, models and logs"
else
  say "Kept config/state/models in $SB_HOME and logs in $LOG_DIR (use --purge to delete)"
fi
say "Done. NAS folders and Obsidian notes were not touched."
