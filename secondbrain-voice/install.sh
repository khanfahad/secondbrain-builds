#!/bin/bash
# =============================================================================
# install.sh: one-command installer for the SecondBrain Voice Pipeline (macOS)
#
#   ./install.sh                     install/upgrade + load the LaunchAgent
#   ./install.sh --download-models   also fetch whisper.cpp fallback + Silero VAD
#   ./install.sh --interval 600      periodic sweep every 10 min (default 300)
#   ./install.sh --no-load           install files only, don't load the agent
#   ./install.sh --skip-ollama       don't build the Ollama summarizer model
#
# Safe to re-run: your secondbrain.conf is never overwritten (a .new copy is
# written beside it when the shipped defaults change).
# =============================================================================
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LABEL="${SB_LABEL:-com.khanfahad.secondbrain-voice}"
SB_HOME="${SB_HOME:-$HOME/Library/Application Support/SecondBrainVoice}"
LOG_DIR="${SB_LOG_DIR:-$HOME/Library/Logs/SecondBrainVoice}"
AGENTS_DIR="$HOME/Library/LaunchAgents"
PLIST="$AGENTS_DIR/$LABEL.plist"
INTERVAL=300
LOAD=1
OLLAMA_SETUP=1
DOWNLOAD_MODELS=0

say()  { printf '==> %s\n' "$*"; }
warn() { printf '[warn] %s\n' "$*" >&2; }
die()  { printf '[error] %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --interval) INTERVAL="${2:?--interval needs seconds}"; shift ;;
    --no-load) LOAD=0 ;;
    --skip-ollama) OLLAMA_SETUP=0 ;;
    --download-models) DOWNLOAD_MODELS=1 ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) die "unknown option: $1" ;;
  esac
  shift
done

[ "$(uname -s)" = "Darwin" ] || die "this installer is for macOS"
case "$INTERVAL" in ''|*[!0-9]*) die "--interval must be seconds" ;; esac
[ "$INTERVAL" -ge 60 ] || die "--interval must be >= 60"
[ "$(id -u)" -ne 0 ] || [ "${SB_ALLOW_ROOT:-0}" = 1 ] || die "run as your normal user, not root (this is a per-user LaunchAgent)"

for f in bin/secondbrain-voice.sh prompts/summarize.prompt.md config/secondbrain.conf \
         launchd/com.khanfahad.secondbrain-voice.plist.template ollama/Modelfile uninstall.sh; do
  [ -f "$HERE/$f" ] || die "bundle incomplete: missing $f"
done
/bin/bash -n "$HERE/bin/secondbrain-voice.sh" || die "syntax error in secondbrain-voice.sh"

say "Installing to: $SB_HOME"
mkdir -p "$SB_HOME/bin" "$SB_HOME/prompts" "$SB_HOME/ollama" "$SB_HOME/models" "$SB_HOME/state" "$LOG_DIR" "$AGENTS_DIR"
chmod 700 "$SB_HOME" "$SB_HOME/state"

install -m 755 "$HERE/bin/secondbrain-voice.sh" "$SB_HOME/bin/secondbrain-voice.sh"
install -m 644 "$HERE/ollama/Modelfile" "$SB_HOME/ollama/Modelfile"
install -m 755 "$HERE/uninstall.sh" "$SB_HOME/uninstall.sh"

# Prompt: keep a backup if you edited the installed copy.
if [ -f "$SB_HOME/prompts/summarize.prompt.md" ] && ! cmp -s "$HERE/prompts/summarize.prompt.md" "$SB_HOME/prompts/summarize.prompt.md"; then
  cp "$SB_HOME/prompts/summarize.prompt.md" "$SB_HOME/prompts/summarize.prompt.md.bak.$(date +%Y%m%d%H%M%S)"
  say "Backed up your edited prompt template"
fi
install -m 644 "$HERE/prompts/summarize.prompt.md" "$SB_HOME/prompts/summarize.prompt.md"

# Config: never clobber.
if [ ! -f "$SB_HOME/secondbrain.conf" ]; then
  install -m 600 "$HERE/config/secondbrain.conf" "$SB_HOME/secondbrain.conf"
  say "Wrote default config: $SB_HOME/secondbrain.conf"
elif ! cmp -s "$HERE/config/secondbrain.conf" "$SB_HOME/secondbrain.conf"; then
  install -m 600 "$HERE/config/secondbrain.conf" "$SB_HOME/secondbrain.conf.new"
  say "Kept your config; shipped defaults saved as secondbrain.conf.new for comparison"
fi

# Ollama summarizer model (num_ctx 32768 wrapper).
if [ "$OLLAMA_SETUP" = 1 ]; then
  OLLAMA="$(command -v ollama || true)"
  if [ -n "$OLLAMA" ]; then
    say "Building Ollama model 'secondbrain-summarizer' (pulls the base model on first run)"
    if ! "$OLLAMA" create secondbrain-summarizer -f "$SB_HOME/ollama/Modelfile"; then
      warn "ollama create failed: is the Ollama app running? Re-run install.sh later."
    fi
  else
    warn "ollama not on PATH: install from https://ollama.com, then re-run install.sh"
  fi
fi

# whisper.cpp fallback models (optional download).
WM="$SB_HOME/models/ggml-large-v3-turbo.bin"
VM="$SB_HOME/models/ggml-silero-v5.1.2.bin"
if [ "$DOWNLOAD_MODELS" = 1 ]; then
  if [ ! -f "$WM" ]; then
    say "Downloading whisper.cpp large-v3-turbo (~1.6 GB)"
    curl -fL --retry 3 -o "$WM.part" https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo.bin && mv "$WM.part" "$WM"
  fi
  if [ ! -f "$VM" ]; then
    say "Downloading Silero VAD v5.1.2"
    curl -fL --retry 3 -o "$VM.part" https://huggingface.co/ggml-org/whisper-vad/resolve/main/ggml-silero-v5.1.2.bin && mv "$VM.part" "$VM"
  fi
elif [ ! -f "$WM" ] || [ ! -f "$VM" ]; then
  warn "fallback models not present; run ./install.sh --download-models (or see docs/DAY1-CHECKLIST.md)"
fi

# LaunchAgent.
say "Rendering LaunchAgent $PLIST"
xml_sed_escape() { # XML-escape, then escape for a sed replacement using '|'
  printf '%s' "$1" | sed -e 's/&/\&amp;/g; s/</\&lt;/g; s/>/\&gt;/g' -e 's/[|\\&]/\\&/g'
}
TMP_PLIST="$(mktemp "${TMPDIR:-/tmp}/sbv-plist.XXXXXX")"
sed -e "s|__LABEL__|$(xml_sed_escape "$LABEL")|g" \
    -e "s|__SCRIPT__|$(xml_sed_escape "$SB_HOME/bin/secondbrain-voice.sh")|g" \
    -e "s|__SB_HOME__|$(xml_sed_escape "$SB_HOME")|g" \
    -e "s|__LOG_DIR__|$(xml_sed_escape "$LOG_DIR")|g" \
    -e "s|__INTERVAL__|$INTERVAL|g" \
    "$HERE/launchd/com.khanfahad.secondbrain-voice.plist.template" >"$TMP_PLIST"
if grep -q '__[A-Z_]*__' "$TMP_PLIST"; then rm -f "$TMP_PLIST"; die "unrendered placeholder in plist"; fi
plutil -lint "$TMP_PLIST" >/dev/null || { rm -f "$TMP_PLIST"; die "rendered plist failed plutil -lint"; }
mv "$TMP_PLIST" "$PLIST"
chmod 644 "$PLIST"

if [ "$LOAD" = 1 ]; then
  DOMAIN="gui/$(id -u)"
  launchctl bootout "$DOMAIN/$LABEL" >/dev/null 2>&1 || true
  launchctl enable "$DOMAIN/$LABEL" >/dev/null 2>&1 || true
  if launchctl bootstrap "$DOMAIN" "$PLIST"; then
    say "Loaded $LABEL into $DOMAIN (StartOnMount + every ${INTERVAL}s + at login)"
  else
    die "launchctl bootstrap failed (are you logged in to the GUI session? try: launchctl bootstrap $DOMAIN \"$PLIST\")"
  fi
else
  say "Skipped loading (--no-load). Load with: launchctl bootstrap gui/$(id -u) \"$PLIST\""
fi

say "Preflight:"
/bin/bash "$SB_HOME/bin/secondbrain-voice.sh" --doctor || warn "doctor reported problems (see above); fix them, then: launchctl kickstart -k gui/$(id -u)/$LABEL"

cat <<NEXT

Installed. Next steps (details in docs/DAY1-CHECKLIST.md):
  * Edit config:   open -e "$SB_HOME/secondbrain.conf"
  * Dry run:       /bin/bash "$SB_HOME/bin/secondbrain-voice.sh" --dry-run
  * Run now:       launchctl kickstart -k gui/$(id -u)/$LABEL
  * Logs:          tail -f "$LOG_DIR/secondbrain-voice.log"
  * Uninstall:     "$SB_HOME/uninstall.sh"
NEXT
