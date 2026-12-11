#!/bin/bash
# Runs every check for the bundle and saves the full output to tests/TEST-OUTPUT.txt.
# Usage (from research-scanners/): bash tests/run_checks.sh [path-to-python-bin-dir]
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
BIN="${1:-.venv/bin}"
OUT="tests/TEST-OUTPUT.txt"
status=0

run() {
  local title="$1"; shift
  {
    echo
    echo "=================================================================="
    echo "\$ $title"
    echo "=================================================================="
  } >>"$OUT"
  if "$@" >>"$OUT" 2>&1; then
    echo "[exit 0]" >>"$OUT"
  else
    local rc=$?
    echo "[exit $rc]" >>"$OUT"
    status=1
  fi
}

{
  echo "Research Scanners: full check run"
  echo "Date (UTC): $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "Python: $("$BIN/python" --version 2>&1)"
  echo "Platform: $(uname -sm)"
  echo "Network: none used. Every HTTP call in the tests is served by httpx.MockTransport"
  echo "from the MOCK fixtures in tests/fixtures/."
} >"$OUT"

run "pytest -v (unit + end-to-end)" "$BIN/python" -m pytest -v -p no:cacheprovider \
  --cov=core --cov=scanners --cov=outputs --cov=cli --cov-report=term-missing
run "ruff check ." "$BIN/ruff" check --no-cache .
run "ruff format --check ." "$BIN/ruff" format --check --no-cache .
run "mypy (strict: cli.py core scanners outputs)" "$BIN/mypy" --no-incremental
run "mypy tests (check-untyped-defs)" "$BIN/mypy" --no-incremental --check-untyped-defs \
  --warn-unused-ignores tests
run "yamllint -c .yamllint config/*.yaml" "$BIN/yamllint" -c .yamllint config/*.yaml
if command -v xmllint >/dev/null; then
  run "xmllint --noout launchd/*.plist.template" xmllint --noout launchd/*.plist.template
fi
if command -v plutil >/dev/null; then
  run "plutil -lint launchd/*.plist.template" plutil -lint launchd/*.plist.template
fi
run "bash -n install.sh uninstall.sh tests/run_checks.sh" \
  bash -c 'bash -n install.sh && bash -n uninstall.sh && bash -n tests/run_checks.sh'
SC="$(command -v shellcheck || echo "$BIN/shellcheck")"
if [ -x "$SC" ]; then
  run "shellcheck -S warning install.sh uninstall.sh tests/run_checks.sh" "$SC" -S warning install.sh uninstall.sh tests/run_checks.sh
fi

echo >>"$OUT"
if [ "$status" -eq 0 ]; then echo "ALL CHECKS PASSED" >>"$OUT"; else echo "SOME CHECKS FAILED" >>"$OUT"; fi
tail -1 "$OUT"
exit "$status"
