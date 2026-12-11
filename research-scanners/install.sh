#!/bin/bash
# =============================================================================
# install.sh: install or upgrade Research Scanners on the Mac mini (macOS)
#
#   ./install.sh                        install + load monthly CFP job and Work Bot
#   ./install.sh --with-weekly-grants   also load the weekly (Sunday 08:30) grant digest
#   ./install.sh --no-bot               don't load the Telegram bot LaunchAgent
#   ./install.sh --no-load              install files only, load nothing
#   ./install.sh --python /path/python3.12   use a specific Python 3.12
#
# Run it from Terminal in your logged-in GUI session, as your normal user.
# Scheduled jobs run the bundle's own venv Python directly, so /bin/bash does
# NOT need Full Disk Access. Your .env, config/ edits and state are never
# overwritten (shipped config changes are saved beside yours as *.new).
# =============================================================================
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RS_HOME="${RS_HOME:-$HOME/Library/Application Support/ResearchScanners}"
LOG_DIR="${RS_LOG_DIR:-$HOME/Library/Logs/ResearchScanners}"
AGENTS_DIR="$HOME/Library/LaunchAgents"
PREFIX="com.khanfahad.research-scanner"
PYTHON=""
LOAD=1
BOT=1
WEEKLY=0

say()  { printf '==> %s\n' "$*"; }
warn() { printf '[warn] %s\n' "$*" >&2; }
die()  { printf '[error] %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --with-weekly-grants) WEEKLY=1 ;;
    --no-bot) BOT=0 ;;
    --no-load) LOAD=0 ;;
    --python) PYTHON="${2:?--python needs a path}"; shift ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    *) die "unknown option: $1" ;;
  esac
  shift
done

[ "$(uname -s)" = "Darwin" ] || die "this installer is for macOS"
[ "$(id -u)" -ne 0 ] || die "run as your normal user, not root (these are per-user LaunchAgents)"
case "$RS_HOME" in ''|/|"$HOME"|"$HOME/") die "refusing RS_HOME='$RS_HOME'" ;; esac

if [ -z "$PYTHON" ]; then
  for c in /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12 "$(command -v python3.12 || true)"; do
    if [ -n "$c" ] && [ -x "$c" ]; then PYTHON="$c"; break; fi
  done
fi
[ -n "$PYTHON" ] || die "Python 3.12 not found: brew install python@3.12 (or pass --python)"
"$PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info[:2] >= (3, 12) else 1)' \
  || die "$PYTHON is not Python 3.12+"

for f in cli.py pyproject.toml .env.example config/settings.yaml config/research_profile.yaml \
         config/grant_sources.yaml config/journals.yaml uninstall.sh \
         launchd/$PREFIX.cfps.plist.template launchd/$PREFIX.bot.plist.template \
         launchd/$PREFIX.grants-weekly.plist.template; do
  [ -f "$HERE/$f" ] || die "bundle incomplete: missing $f"
done

say "Installing to: $RS_HOME"
mkdir -p "$RS_HOME/config" "$RS_HOME/state" "$LOG_DIR" "$AGENTS_DIR"
chmod 700 "$RS_HOME" "$RS_HOME/state"

# Program files (replaced on upgrade).
for d in core scanners outputs launchd docs; do
  rm -rf "${RS_HOME:?}/$d"
  cp -R "$HERE/$d" "$RS_HOME/$d"
done
install -m 644 "$HERE/cli.py" "$RS_HOME/cli.py"
install -m 644 "$HERE/pyproject.toml" "$RS_HOME/pyproject.toml"
[ -f "$HERE/README.md" ] && install -m 644 "$HERE/README.md" "$RS_HOME/README.md"
install -m 755 "$HERE/uninstall.sh" "$RS_HOME/uninstall.sh"
install -m 644 "$HERE/.env.example" "$RS_HOME/.env.example"

# Config: never clobber your edits.
for f in settings.yaml research_profile.yaml grant_sources.yaml journals.yaml; do
  if [ ! -f "$RS_HOME/config/$f" ]; then
    install -m 644 "$HERE/config/$f" "$RS_HOME/config/$f"
  elif ! cmp -s "$HERE/config/$f" "$RS_HOME/config/$f"; then
    install -m 644 "$HERE/config/$f" "$RS_HOME/config/$f.new"
    say "Kept your config/$f; shipped version saved as config/$f.new"
  fi
done

# Secrets: create .env from the example once, private to you.
if [ ! -f "$RS_HOME/.env" ]; then
  install -m 600 "$HERE/.env.example" "$RS_HOME/.env"
  say "Created $RS_HOME/.env from .env.example: add your Work Bot token and Telegram user id"
fi
chmod 600 "$RS_HOME/.env"

# Virtualenv with pinned-minimum dependencies from PyPI.
if [ ! -x "$RS_HOME/.venv/bin/python" ]; then
  say "Creating virtualenv with $PYTHON"
  "$PYTHON" -m venv "$RS_HOME/.venv"
fi
"$RS_HOME/.venv/bin/python" -m pip install --quiet --upgrade pip
"$RS_HOME/.venv/bin/python" -m pip install --quiet "$RS_HOME"
VENV_PY="$RS_HOME/.venv/bin/python"

xml_sed_escape() { printf '%s' "$1" | sed -e 's/&/\&amp;/g; s/</\&lt;/g; s/>/\&gt;/g' -e 's/[|\\&]/\\&/g'; }

render() { # $1 = job suffix
  local label="$PREFIX.$1" tmp
  tmp="$(mktemp "${TMPDIR:-/tmp}/rs-plist.XXXXXX")"
  sed -e "s|__LABEL__|$(xml_sed_escape "$label")|g" \
      -e "s|__PYTHON__|$(xml_sed_escape "$VENV_PY")|g" \
      -e "s|__RS_HOME__|$(xml_sed_escape "$RS_HOME")|g" \
      -e "s|__LOG_DIR__|$(xml_sed_escape "$LOG_DIR")|g" \
      "$HERE/launchd/$label.plist.template" >"$tmp"
  if grep -q '__[A-Z_]*__' "$tmp"; then rm -f "$tmp"; die "unrendered placeholder in $label"; fi
  plutil -lint "$tmp" >/dev/null || { rm -f "$tmp"; die "rendered $label failed plutil -lint"; }
  mv "$tmp" "$AGENTS_DIR/$label.plist"
  chmod 644 "$AGENTS_DIR/$label.plist"
}

load() { # $1 = job suffix
  local label="$PREFIX.$1" domain
  domain="gui/$(id -u)"
  launchctl bootout "$domain/$label" >/dev/null 2>&1 || true
  launchctl enable "$domain/$label" >/dev/null 2>&1 || true
  launchctl bootstrap "$domain" "$AGENTS_DIR/$label.plist" \
    || die "launchctl bootstrap failed for $label (are you in the logged-in GUI session?)"
  say "Loaded $label"
}

JOBS="cfps"
if [ "$BOT" = 1 ]; then
  if grep -Eq '^TELEGRAM_BOT_TOKEN=[^[:space:]]+' "$RS_HOME/.env" \
     && grep -Eq '^TELEGRAM_ALLOWED_USER_ID=[0-9]+' "$RS_HOME/.env"; then
    JOBS="$JOBS bot"
  else
    warn "Work Bot not loaded yet: add TELEGRAM_BOT_TOKEN and TELEGRAM_ALLOWED_USER_ID to"
    warn "  $RS_HOME/.env, then run ./install.sh again."
  fi
fi
[ "$WEEKLY" = 1 ] && JOBS="$JOBS grants-weekly"
for j in $JOBS; do render "$j"; done

if [ "$LOAD" = 1 ]; then
  for j in $JOBS; do load "$j"; done
else
  say "Skipped loading (--no-load)"
fi

say "Doctor (checks .env, Ollama, SQLite, folders and every source URL):"
"$VENV_PY" "$RS_HOME/cli.py" --home "$RS_HOME" --doctor || warn "doctor reported failures (see above)"

cat <<NEXT

Installed. Next steps (docs/DAY1-SETUP.md):
  * Secrets:   open -e "$RS_HOME/.env"
  * Doctor:    "$VENV_PY" "$RS_HOME/cli.py" --home "$RS_HOME" --doctor
  * Dry run:   "$VENV_PY" "$RS_HOME/cli.py" --home "$RS_HOME" --dry-run grants
  * CFPs now:  launchctl kickstart -k gui/$(id -u)/$PREFIX.cfps
  * Logs:      ls "$LOG_DIR"
  * Uninstall: "$RS_HOME/uninstall.sh"
NEXT
