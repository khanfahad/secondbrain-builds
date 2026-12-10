#!/bin/bash
# =============================================================================
# tests/run_tests.sh: static checks + the full end-to-end suite.
#
#   tests/run_tests.sh                 run with /bin/bash (bash 3.2 on macOS)
#   SB_EXTRA_BASH=/path/to/bash-3.2 tests/run_tests.sh   also run under another bash
#
# Needs python3. Uses shellcheck if it's installed.
# =============================================================================
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$HERE")"
cd "$ROOT" || exit 1
FAIL=0
SCRIPTS="bin/secondbrain-voice.sh install.sh uninstall.sh tests/run_tests.sh tests/mocks/mw tests/mocks/ollama tests/mocks/whisper-cli"

echo "== Environment"
echo "   date:    $(date '+%Y-%m-%d %H:%M:%S %Z')"
echo "   host:    $(uname -s) $(uname -r) $(uname -m)"
echo "   python:  $(python3 --version 2>&1)"

echo "== Syntax check (bash -n)"
BASHES="/bin/bash"
[ -n "${SB_EXTRA_BASH:-}" ] && BASHES="$BASHES $SB_EXTRA_BASH"
for b in $BASHES; do
  for f in $SCRIPTS; do
    if "$b" -n "$f"; then :; else echo "   FAIL: $b -n $f"; FAIL=1; fi
  done
  echo "   ok: $("$b" --version | head -n 1)"
done

echo "== Plist template is well-formed XML"
python3 - <<'PY' || FAIL=1
import plistlib
s = open("launchd/com.khanfahad.secondbrain-voice.plist.template", encoding="utf-8").read()
s = s.replace("__INTERVAL__", "300")
p = plistlib.loads(s.encode())
assert p["StartOnMount"] is True and p["RunAtLoad"] is True and p["LimitLoadToSessionType"] == "Aqua"
print("   ok: keys", ", ".join(sorted(p)))
PY

echo "== shellcheck"
if command -v shellcheck >/dev/null 2>&1; then
  # shellcheck disable=SC2086
  if shellcheck -s bash -S warning $SCRIPTS; then echo "   ok: $(shellcheck --version | sed -n 's/^version: /shellcheck /p') (severity >= warning): clean"; else FAIL=1; fi
else
  echo "   skipped (shellcheck not installed: brew install shellcheck)"
fi

for b in $BASHES; do
  echo
  echo "== End-to-end suite under: $("$b" --version | head -n 1)"
  if SB_TEST_BASH="$b" python3 -W error::ResourceWarning "$HERE/test_pipeline.py" -v 2>&1; then :; else FAIL=1; fi
done

echo
if [ "$FAIL" -eq 0 ]; then echo "ALL CHECKS PASSED"; else echo "SOME CHECKS FAILED"; fi
exit "$FAIL"
