#!/bin/bash
# =============================================================================
# install.sh: install or upgrade kanban-agents on macOS (per-user, no sudo)
#
#   ./install.sh                    install/upgrade, then load the 3 LaunchAgents
#   ./install.sh --no-load          install files only; don't load the agents
#   ./install.sh --interval 3600    triage interval in seconds (default 3600)
#   ./install.sh --python PATH      Python 3.11+ to build the venv with
#
# Installs to  ~/Library/Application Support/KanbanAgents/{app,venv,state,.env}
# Logs to      ~/Library/Logs/KanbanAgents/
# Agents       ~/Library/LaunchAgents/<prefix>.{triage,bot,synthesize}.plist
# Your .env and state are never overwritten. Your vault is never touched here
# (run `kanban-agent --init-vault` yourself after editing .env).
# =============================================================================
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_HOME="${KA_HOME:-$HOME/Library/Application Support/KanbanAgents}"
LOG_DIR="${KA_LOG_DIR:-$HOME/Library/Logs/KanbanAgents}"
PREFIX="${KA_LABEL_PREFIX:-com.local.kanban-agents}"
AGENTS_DIR="$HOME/Library/LaunchAgents"
INTERVAL=3600
LOAD=1
PY="${KA_PYTHON:-}"

say()  { printf '==> %s\n' "$*"; }
warn() { printf '[warn] %s\n' "$*" >&2; }
die()  { printf '[error] %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --interval) INTERVAL="${2:?--interval needs seconds}"; shift ;;
    --no-load) LOAD=0 ;;
    --python) PY="${2:?--python needs a path}"; shift ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    *) die "unknown option: $1" ;;
  esac
  shift
done

[ "$(uname -s)" = "Darwin" ] || die "this installer is for macOS"
[ "$(id -u)" -ne 0 ] || die "run as your normal user, not root (these are per-user LaunchAgents)"
case "$INTERVAL" in ''|*[!0-9]*) die "--interval must be seconds" ;; esac
[ "$INTERVAL" -ge 300 ] || die "--interval must be >= 300"
case "$APP_HOME" in "$HOME"/*) ;; *) die "KA_HOME must be inside your home folder" ;; esac

if [ -z "$PY" ]; then
  for c in /opt/homebrew/bin/python3 /usr/local/bin/python3 python3; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then
      PY="$(command -v "$c")"; break
    fi
  done
fi
[ -n "$PY" ] || die "need Python 3.11+ (brew install python@3.12), or pass --python"

for f in kanban_core/cli.py executor/runner.py prompts/gatekeeper.md requirements.txt .env.example \
         scripts/render_plists.py launchd/kanban-agents.triage.plist.template uninstall.sh; do
  [ -f "$HERE/$f" ] || die "bundle incomplete: missing $f"
done

say "Installing to: $APP_HOME"
mkdir -p "$APP_HOME/state" "$LOG_DIR" "$AGENTS_DIR"
chmod 700 "$APP_HOME" "$APP_HOME/state"

# Copy the bundle (code, prompts, templates). Tests aren't needed at runtime.
STAGE="$(mktemp -d "${TMPDIR:-/tmp}/kanban-agents.XXXXXX")"
( cd "$HERE" && tar --exclude='./tests' --exclude='./.venv' --exclude='*/__pycache__' --exclude='./.env' -cf - . ) \
  | ( cd "$STAGE" && tar -xf - )
if [ -d "${APP_HOME:?}/app" ]; then
  mv "${APP_HOME:?}/app" "${STAGE:?}.old"
fi
mv "$STAGE" "${APP_HOME:?}/app"
[ -d "${STAGE:?}.old" ] && rm -rf "${STAGE:?}.old"

if [ ! -x "$APP_HOME/venv/bin/python" ]; then
  say "Creating venv with $PY"
  "$PY" -m venv "$APP_HOME/venv"
fi
"$APP_HOME/venv/bin/python" -m pip install --quiet --upgrade pip
"$APP_HOME/venv/bin/python" -m pip install --quiet -r "$APP_HOME/app/requirements.txt"

ENV_FILE="$APP_HOME/.env"
if [ ! -f "$ENV_FILE" ]; then
  say "Creating $ENV_FILE from .env.example (edit it next)"
  cp "$HERE/.env.example" "$ENV_FILE"
  KEY="$("$APP_HOME/venv/bin/python" -c 'import secrets; print(secrets.token_hex(32))')"
  /usr/bin/sed -i '' "s|^ACTION_SIGNING_KEY=.*|ACTION_SIGNING_KEY=$KEY|" "$ENV_FILE"
  /usr/bin/sed -i '' "s|^STATE_DIR=.*|STATE_DIR=$APP_HOME/state|" "$ENV_FILE"
else
  say "Keeping your existing .env"
fi
chmod 600 "$ENV_FILE"

say "Rendering LaunchAgents ($PREFIX.*)"
RENDER_DIR="$(mktemp -d "${TMPDIR:-/tmp}/kanban-plists.XXXXXX")"
"$APP_HOME/venv/bin/python" "$APP_HOME/app/scripts/render_plists.py" \
  --out "$RENDER_DIR" --python "$APP_HOME/venv/bin/python" --app-dir "$APP_HOME/app" \
  --env-file "$ENV_FILE" --log-dir "$LOG_DIR" --label-prefix "$PREFIX" --interval "$INTERVAL" >/dev/null
for job in triage bot synthesize; do
  src="$RENDER_DIR/$PREFIX.$job.plist"
  /usr/bin/plutil -lint "$src" >/dev/null || die "plist failed plutil -lint: $src"
  launchctl bootout "gui/$(id -u)/$PREFIX.$job" 2>/dev/null || true
  install -m 644 "$src" "$AGENTS_DIR/$PREFIX.$job.plist"
done
rm -rf "${RENDER_DIR:?}"

mkdir -p "$HOME/.local/bin"
cat > "$HOME/.local/bin/kanban-agent" <<WRAP
#!/bin/bash
export KA_HOME="$APP_HOME"
exec "$APP_HOME/app/bin/kanban-agent" "\$@"
WRAP
chmod 755 "$HOME/.local/bin/kanban-agent"

if [ "$LOAD" = 1 ]; then
  if grep -qE '^(VAULT_PATH|OLLAMA_MODEL|TELEGRAM_WORK_BOT_TOKEN|TELEGRAM_ALLOWED_USER_ID)=$' "$ENV_FILE"; then
    warn ".env still has empty required values; not loading the agents yet."
    warn "Edit $ENV_FILE, run: kanban-agent --doctor, then run ./install.sh again."
  else
    for job in triage bot synthesize; do
      launchctl bootstrap "gui/$(id -u)" "$AGENTS_DIR/$PREFIX.$job.plist"
    done
    say "Loaded: $PREFIX.triage (every ${INTERVAL}s), $PREFIX.bot (always on), $PREFIX.synthesize (weekly)"
  fi
fi

say "Done. Next: kanban-agent --doctor   (wrapper installed in ~/.local/bin)"
