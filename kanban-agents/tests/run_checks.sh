#!/usr/bin/env bash
# Run every check for the bundle and save the full output to tests/TEST-OUTPUT.txt.
#
#   tests/run_checks.sh            # from kanban-agents/, with dev deps installed
#
# Runs: ruff check, ruff format --check, mypy (strict), pytest -v, XML/plist
# validation of the rendered LaunchAgents (plistlib + xmllint, and plutil -lint
# when it exists, i.e. on macOS), and bash -n on the shell scripts.
# Exits non-zero if any check fails.
set -uo pipefail

cd "$(dirname "$0")/.."
OUT="tests/TEST-OUTPUT.txt"
TMP_RENDER="$(mktemp -d)"
trap 'rm -rf "${TMP_RENDER:?}"' EXIT
FAILED=0

run() {
  local title="$1"; shift
  {
    echo
    echo "================================================================"
    echo "== ${title}"
    echo "== \$ $*"
    echo "================================================================"
  } >>"$OUT"
  if "$@" >>"$OUT" 2>&1; then
    echo "-- RESULT: PASS (${title})" >>"$OUT"
  else
    echo "-- RESULT: FAIL (${title})" >>"$OUT"
    FAILED=1
  fi
}

{
  echo "kanban-agents verification run"
  echo "date (UTC): $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "host: $(uname -s) $(uname -m)"
  echo "python: $(python3 --version 2>&1)"
  echo "ruff: $(ruff --version 2>&1)"
  echo "mypy: $(mypy --version 2>&1)"
  echo "pytest: $(python3 -m pytest --version 2>&1)"
  echo "All test data is synthetic. No real clinical, patient or personal data is used."
} >"$OUT"

run "ruff lint" ruff check .
run "ruff format check" ruff format --check .
run "mypy (strict)" mypy .
run "pytest unit + end-to-end" python3 -m pytest -v -p no:cacheprovider tests

run "render LaunchAgent plists (validated with plistlib)" \
  python3 scripts/render_plists.py --out "$TMP_RENDER" \
    --python "/Users/someone/Library/Application Support/KanbanAgents/venv/bin/python" \
    --app-dir "/Users/someone/Library/Application Support/KanbanAgents/app" \
    --env-file "/Users/someone/Library/Application Support/KanbanAgents/app/.env" \
    --log-dir "/Users/someone/Library/Logs/KanbanAgents"

if command -v xmllint >/dev/null 2>&1; then
  for f in "$TMP_RENDER"/*.plist; do
    run "xmllint well-formedness: $(basename "$f")" xmllint --noout "$f"
  done
else
  echo "-- SKIPPED: xmllint not installed" >>"$OUT"
fi

if command -v plutil >/dev/null 2>&1; then
  for f in "$TMP_RENDER"/*.plist; do
    run "plutil -lint: $(basename "$f")" plutil -lint "$f"
  done
else
  {
    echo
    echo "-- NOT RUN: plutil -lint and launchctl bootstrap are macOS-only and do not"
    echo "   exist on this $(uname -s) VM. install.sh runs plutil -lint on the Mac"
    echo "   before loading anything. See docs/DAY1-SETUP.md for the on-Mac checks."
  } >>"$OUT"
fi

for s in install.sh uninstall.sh tests/run_checks.sh; do
  run "bash -n ${s}" bash -n "$s"
done

{
  echo
  echo "================================================================"
  if [ "$FAILED" -eq 0 ]; then echo "== OVERALL: ALL CHECKS PASSED"; else echo "== OVERALL: SOME CHECKS FAILED"; fi
  echo "================================================================"
} >>"$OUT"

tail -n 3 "$OUT"
exit "$FAILED"
