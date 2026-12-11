#!/bin/bash
# =============================================================================
# secondbrain-voice.sh: C19 recorder -> NAS -> transcription -> Obsidian
# -----------------------------------------------------------------------------
# Pipeline (one run = one pass, launched by launchd on mount and on a timer):
#
#   smb://KhanServer.local/Audio-Pipeline
#     01-Inbox-Raw  --(clinical guard)--> 05-Clinical-Hold   (never touched again)
#          |
#          v  claim (atomic rename on the share)
#     02-Processing --> mw (WhisperKit Large v3 Turbo | Qwen3-ASR) --persist
#          |              `-- on failure/timeout/empty: whisper-cli + Silero VAD
#          |          --> content backstop scan (clinical keywords)
#          |          --> Ollama summary (Arabic preserved, speaker ownership)
#          |          --> Obsidian  Voice Log/YYYY-MM-DD.md
#          |          --> UGOS KB   06-Knowledge-Base-TXT/*.txt
#          v
#     03-Archive/YYYY-MM-DD/        (or 04-Failed after MAX_JOB_ATTEMPTS)
#
# Written for /bin/bash 3.2 (the macOS system bash): no associative arrays,
# no ${x,,}, no mapfile, no `timeout` binary.
# =============================================================================

SB_VERSION="2.0.0"

set -u
set -o pipefail
umask 077

# Text processing runs byte-wise in the C locale. That's deterministic and
# avoids macOS sed's "illegal byte sequence" errors. Arabic text passes
# through unchanged as UTF-8 bytes. External tools (mw, whisper-cli, ollama)
# are run with a UTF-8 locale (see SB_TOOL_LOCALE).
export LC_ALL=C
SB_TOOL_LOCALE="${SB_TOOL_LOCALE:-en_US.UTF-8}"
_sb_norm_locale() { tr '[:upper:]' '[:lower:]' | tr -d -- '-'; }
if command -v locale >/dev/null 2>&1; then
  _sb_locales=$(locale -a 2>/dev/null | _sb_norm_locale)
  if ! printf '%s\n' "$_sb_locales" | grep -qxF -- "$(printf '%s' "$SB_TOOL_LOCALE" | _sb_norm_locale)"; then
    # Not installed here (e.g. a minimal Linux CI image). Fall back quietly.
    if printf '%s\n' "$_sb_locales" | grep -qxF 'c.utf8'; then SB_TOOL_LOCALE="C.UTF-8"; else SB_TOOL_LOCALE="C"; fi
  fi
  unset _sb_locales
fi

SB_SELF="${BASH_SOURCE[0]}"
SB_SELF_DIR="$(cd "$(dirname "$SB_SELF")" && pwd)"
SB_HOME="${SB_HOME:-$HOME/Library/Application Support/SecondBrainVoice}"
SB_CONFIG="${SB_CONFIG:-$SB_HOME/secondbrain.conf}"
SB_STATE_DIR="${SB_STATE_DIR:-$SB_HOME/state}"
SB_LOG_DIR="${SB_LOG_DIR:-$HOME/Library/Logs/SecondBrainVoice}"

EX_OK=0
EX_JOBFAIL=1
EX_CONFIG=78

# ----------------------------------------------------------------------------
# Defaults (overridden by $SB_CONFIG)
# ----------------------------------------------------------------------------
set_defaults() {
  SMB_URL="smb://KhanServer.local/Audio-Pipeline"
  SMB_MOUNT="/Volumes/Audio-Pipeline"
  REQUIRE_MOUNT=1
  AUTO_MOUNT=1
  INBOX_DIRNAME="01-Inbox-Raw"
  PROCESSING_DIRNAME="02-Processing"
  ARCHIVE_DIRNAME="03-Archive"
  FAILED_DIRNAME="04-Failed"
  CLINICAL_HOLD_DIRNAME="05-Clinical-Hold"
  UGOS_EXPORT_DIR="/Volumes/Audio-Pipeline/06-Knowledge-Base-TXT"
  AUDIO_EXTENSIONS="wav mp3 m4a flac ogg opus aac aif aiff caf"
  MIN_FILE_AGE_SEC=60
  INBOX_MAX_DEPTH=4
  MAX_FILES_PER_RUN=0

  OBSIDIAN_VOICE_LOG_DIR="/Users/khanfahad/Documents/Obsidian/SecondBrain/Voice Log"
  SPEAKER_ME="Fahad"
  INCLUDE_FULL_TRANSCRIPT=1

  MW_BIN="/usr/local/bin/mw"
  MW_SUBCOMMAND="transcribe"
  MW_BASE_ARGS="--speakers --language multilingual"
  MW_PERSIST_FLAG="--persist"
  MW_MODEL_FLAG="--model"
  MW_OUTPUT_FLAG=""
  MW_TIMEOUT_SEC=1800
  ASR_ENGINE="whisperkit"
  MW_MODEL_WHISPERKIT="whisperkit-large-v3-turbo"
  MW_MODEL_QWEN3="qwen3-asr"
  ASR_AB_TEST=0
  ASR_BILINGUAL_ENGINE=""
  BILINGUAL_TAGS="ar arabic bilingual en-ar ar-en"

  WHISPER_CLI_BIN="/opt/homebrew/bin/whisper-cli"
  WHISPER_MODEL="$SB_HOME/models/ggml-large-v3-turbo.bin"
  WHISPER_VAD_MODEL="$SB_HOME/models/ggml-silero-v5.1.2.bin"
  WHISPER_LANGUAGE="auto"
  WHISPER_THREADS=8
  WHISPER_TIMEOUT_SEC=3600

  CLINICAL_TAGS="phi hipaa mrn rx dx intake clinic ehr emr"
  CLINICAL_SUBSTRINGS="clinical patient therap psych counsel medical diagnos confidential"
  CLINICAL_MARKER_SUFFIX=".clinical"
  CLINICAL_CONTENT_SCAN=1
  CLINICAL_CONTENT_PATTERNS="patient|patients|diagnosis|diagnosed|MRN|medical record|date of birth|DOB|prescription|dosage|treatment plan|DSM|suicidal"

  OLLAMA_BIN="/usr/local/bin/ollama"
  OLLAMA_MODEL="secondbrain-summarizer"
  OLLAMA_RUN_ARGS="--hidethinking --nowordwrap"
  OLLAMA_TIMEOUT_SEC=900
  OLLAMA_RETRIES=3
  OLLAMA_RETRY_DELAY_SEC=10
  OLLAMA_MAX_CHARS=60000

  MAX_JOB_ATTEMPTS=3

  USB_OFFLOAD_ENABLED=0
  USB_RECORDER_VOLUME="/Volumes/C19"
  USB_RECORDER_SUBDIR=""
  USB_DELETE_AFTER_COPY=0

  NOTIFY=1
  LOG_MAX_BYTES=5242880
  PROMPT_TEMPLATE=""
}

# ----------------------------------------------------------------------------
# Small portable helpers (BSD/macOS userland first, GNU second for CI)
# ----------------------------------------------------------------------------
_GNU_STAT=""
_GNU_DATE=""
detect_userland() {
  if stat -c %Y / >/dev/null 2>&1; then _GNU_STAT=1; else _GNU_STAT=0; fi
  if date -d @0 +%Y >/dev/null 2>&1; then _GNU_DATE=1; else _GNU_DATE=0; fi
}
file_mtime() { if [ "$_GNU_STAT" = 1 ]; then stat -c %Y "$1"; else stat -f %m "$1"; fi; }
file_size()  { if [ "$_GNU_STAT" = 1 ]; then stat -c %s "$1"; else stat -f %z "$1"; fi; }
epoch_fmt() { # epoch fmt
  if [ "$_GNU_DATE" = 1 ]; then date -d "@$1" "+$2"; else date -r "$1" "+$2"; fi
}
now_epoch() { date +%s; }
lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }
sha256_file() {
  if command -v shasum >/dev/null 2>&1; then shasum -a 256 "$1" | awk '{print $1}'
  else sha256sum "$1" | awk '{print $1}'; fi
}
sha256_str() {
  if command -v shasum >/dev/null 2>&1; then printf '%s' "$1" | shasum -a 256 | awk '{print $1}'
  else printf '%s' "$1" | sha256sum | awk '{print $1}'; fi
}
is_uint() { case "$1" in ''|*[!0-9]*) return 1 ;; *) return 0 ;; esac; }
trim_file_ws() { # true if file has at least one non-whitespace byte
  [ -s "$1" ] && grep -q '[^[:space:]]' "$1"
}
ARABIC_RE="$(printf '[\330-\333][\200-\277]')"
has_arabic_file() { grep -q "$ARABIC_RE" "$1" 2>/dev/null; }

# ----------------------------------------------------------------------------
# Logging (clinical items are never logged by name)
# ----------------------------------------------------------------------------
LOG_FILE=""
SB_VERBOSE="${SB_VERBOSE:-0}"
log() {
  local lvl="$1"; shift
  local line
  line="$(date '+%Y-%m-%dT%H:%M:%S%z') [$lvl] $*"
  if [ -n "$LOG_FILE" ]; then printf '%s\n' "$line" >>"$LOG_FILE" 2>/dev/null; fi
  if [ "$SB_VERBOSE" = 1 ] || [ -t 2 ]; then printf '%s\n' "$line" >&2; fi
}
info()  { log INFO "$@"; }
warn()  { log WARN "$@"; }
error() { log ERROR "$@"; }
rotate_log() {
  [ -f "$LOG_FILE" ] || return 0
  local sz; sz=$(file_size "$LOG_FILE" 2>/dev/null || echo 0)
  if is_uint "$sz" && [ "$sz" -gt "$LOG_MAX_BYTES" ]; then
    mv -f "$LOG_FILE" "$LOG_FILE.1"
  fi
}
redact() { printf 'clinical-item:%s' "$(sha256_str "$1" | cut -c1-12)"; }

notify() { # title message  (never pass clinical file names here)
  [ "$NOTIFY" = 1 ] || return 0
  command -v osascript >/dev/null 2>&1 || return 0
  local t="$1" m="$2"
  t=$(printf '%s' "$t" | tr -d '"\\'); m=$(printf '%s' "$m" | tr -d '"\\')
  osascript -e "display notification \"$m\" with title \"$t\"" >/dev/null 2>&1 || true
}

# ----------------------------------------------------------------------------
# Config loading & validation
# ----------------------------------------------------------------------------
load_config() {
  set_defaults
  if [ -f "$SB_CONFIG" ]; then
    # shellcheck disable=SC1090
    . "$SB_CONFIG" || { echo "secondbrain-voice: cannot parse $SB_CONFIG" >&2; return 1; }
  fi
  if [ -z "$PROMPT_TEMPLATE" ]; then
    if [ -f "$SB_HOME/prompts/summarize.prompt.md" ]; then
      PROMPT_TEMPLATE="$SB_HOME/prompts/summarize.prompt.md"
    else
      PROMPT_TEMPLATE="$SB_SELF_DIR/../prompts/summarize.prompt.md"
    fi
  fi
  return 0
}

CONFIG_ERRORS=""
cfg_err() { CONFIG_ERRORS="${CONFIG_ERRORS}  - $*
"; }
validate_config() {
  CONFIG_ERRORS=""
  # Hard block: Parakeet must never be used (doesn't handle Arabic).
  local v
  for v in "$ASR_ENGINE" "$ASR_BILINGUAL_ENGINE" "$MW_MODEL_WHISPERKIT" "$MW_MODEL_QWEN3" \
           "$MW_BASE_ARGS" "$MW_SUBCOMMAND" "$WHISPER_MODEL"; do
    case "$(lower "$v")" in *parakeet*) cfg_err "Parakeet is blocked for this pipeline (found in: '$v')";; esac
  done
  case "$ASR_ENGINE" in whisperkit|qwen3) ;; *) cfg_err "ASR_ENGINE must be whisperkit or qwen3 (got '$ASR_ENGINE')";; esac
  case "$ASR_BILINGUAL_ENGINE" in ''|whisperkit|qwen3) ;; *) cfg_err "ASR_BILINGUAL_ENGINE must be empty, whisperkit or qwen3";; esac
  case "$MW_BASE_ARGS" in *--persist*) cfg_err "Don't put --persist in MW_BASE_ARGS; use MW_PERSIST_FLAG (it's withheld for clinical files)";; esac
  local n
  for n in MIN_FILE_AGE_SEC INBOX_MAX_DEPTH MAX_FILES_PER_RUN MW_TIMEOUT_SEC WHISPER_TIMEOUT_SEC \
           OLLAMA_TIMEOUT_SEC OLLAMA_RETRIES OLLAMA_RETRY_DELAY_SEC OLLAMA_MAX_CHARS MAX_JOB_ATTEMPTS \
           ASR_AB_TEST CLINICAL_CONTENT_SCAN REQUIRE_MOUNT AUTO_MOUNT USB_OFFLOAD_ENABLED; do
    eval "v=\${$n}"
    is_uint "$v" || cfg_err "$n must be a non-negative integer (got '$v')"
  done
  [ "${MAX_JOB_ATTEMPTS:-0}" -ge 1 ] 2>/dev/null || cfg_err "MAX_JOB_ATTEMPTS must be >= 1"
  [ "${OLLAMA_RETRIES:-0}" -ge 1 ] 2>/dev/null || cfg_err "OLLAMA_RETRIES must be >= 1"
  [ -n "$CLINICAL_TAGS$CLINICAL_SUBSTRINGS" ] || cfg_err "Clinical guard can't be empty (CLINICAL_TAGS/CLINICAL_SUBSTRINGS)"
  [ -f "$PROMPT_TEMPLATE" ] || cfg_err "Prompt template not found: $PROMPT_TEMPLATE"
  if [ -n "$CONFIG_ERRORS" ]; then
    printf 'secondbrain-voice: configuration errors:\n%s' "$CONFIG_ERRORS" >&2
    [ -n "$LOG_FILE" ] && printf '%s [ERROR] configuration errors:\n%s' "$(date '+%Y-%m-%dT%H:%M:%S%z')" "$CONFIG_ERRORS" >>"$LOG_FILE"
    return 1
  fi
  return 0
}

# ----------------------------------------------------------------------------
# Tagging: clinical guard + bilingual routing
# ----------------------------------------------------------------------------
# Normalize a path into " tok1 tok2 ... " (lowercase alnum tokens, splitting on
# punctuation, camelCase and letter/digit boundaries).
normalize_tokens() {
  local t
  t=$(printf '%s' "$1" \
      | sed -E 's/([a-z])([A-Z])/\1 \2/g; s/([A-Za-z])([0-9])/\1 \2/g; s/([0-9])([A-Za-z])/\1 \2/g' \
      | tr '[:upper:]' '[:lower:]' | tr -cs 'a-z0-9' ' ')
  printf ' %s ' "$t"
}
has_token_tag() { # text "tag list"
  local norm tag tnorm
  norm=$(normalize_tokens "$1")
  for tag in $2; do
    tnorm=$(normalize_tokens "$tag")
    [ "$tnorm" = "  " ] && continue
    case "$norm" in *"$tnorm"*) return 0 ;; esac
  done
  return 1
}
has_substring_tag() { # text "substr list"
  local l s
  l=$(lower "$1")
  for s in $2; do
    s=$(lower "$s")
    case "$l" in *"$s"*) return 0 ;; esac
  done
  return 1
}
# is_clinical <relative path (filename + folders)> [absolute path for sidecar check]
is_clinical() {
  local rel="$1" abs="${2:-}"
  if has_token_tag "$rel" "$CLINICAL_TAGS"; then return 0; fi
  if has_substring_tag "$rel" "$CLINICAL_SUBSTRINGS"; then return 0; fi
  if [ -n "$abs" ] && [ -n "$CLINICAL_MARKER_SUFFIX" ] && [ -e "$abs$CLINICAL_MARKER_SUFFIX" ]; then return 0; fi
  return 1
}
# Defense in depth: every sink (mw --persist, fallback ASR, Obsidian, UGOS)
# calls this, even though clinical files should never reach them.
SB_GUARD_TRIPPED=0
assert_not_clinical() { # abs path
  local p="$1"
  if [ "${SB_JOB_CLINICAL:-0}" = 1 ] || is_clinical "$(basename "$p")" "$p" \
     || is_clinical "${SB_JOB_ORIGIN_REL:-}"; then
    SB_GUARD_TRIPPED=1
    error "GUARD: refused to pass $(redact "$p") to a persistent sink"
    return 3
  fi
  return 0
}
is_audio() {
  local ext e
  case "$1" in *.*) ext=$(lower "${1##*.}") ;; *) return 1 ;; esac
  for e in $AUDIO_EXTENSIONS; do [ "$ext" = "$(lower "$e")" ] && return 0; done
  return 1
}

# ----------------------------------------------------------------------------
# Process helpers
# ----------------------------------------------------------------------------
SB_TMP=""
# run_with_timeout SECS [--stdin FILE] cmd args...   (rc 124 on timeout)
run_with_timeout() {
  local secs="$1"; shift
  local in="/dev/null"
  if [ "${1:-}" = "--stdin" ]; then in="$2"; shift 2; fi
  local marker="$SB_TMP/.timeout.$$.$RANDOM$RANDOM"
  env LC_ALL="$SB_TOOL_LOCALE" LANG="$SB_TOOL_LOCALE" "$@" <"$in" &
  local pid=$!
  (
    sp=""
    trap '[ -n "$sp" ] && kill "$sp" 2>/dev/null; exit 0' TERM
    sleep "$secs" & sp=$!; wait "$sp"
    : >"$marker"
    kill -TERM "$pid" 2>/dev/null
    sleep 5 & sp=$!; wait "$sp"
    kill -KILL "$pid" 2>/dev/null
  ) >/dev/null 2>&1 &
  local wd=$!
  wait "$pid"; local rc=$?
  kill -TERM "$wd" 2>/dev/null; wait "$wd" 2>/dev/null
  if [ -e "$marker" ]; then rm -f "$marker"; return 124; fi
  return "$rc"
}

LOCK_DIR=""
acquire_lock() {
  LOCK_DIR="$SB_STATE_DIR/run.lock"
  if mkdir "$LOCK_DIR" 2>/dev/null; then
    echo "$$" >"$LOCK_DIR/pid"; return 0
  fi
  local opid; opid=$(cat "$LOCK_DIR/pid" 2>/dev/null || true)
  if [ -n "$opid" ] && kill -0 "$opid" 2>/dev/null; then
    info "another run is active (pid $opid); exiting"
    LOCK_DIR=""; return 1
  fi
  warn "removing stale lock (pid ${opid:-unknown})"
  rm -rf "${LOCK_DIR:?}"
  if mkdir "$LOCK_DIR" 2>/dev/null; then echo "$$" >"$LOCK_DIR/pid"; return 0; fi
  LOCK_DIR=""; return 1
}
cleanup() {
  [ -n "$SB_TMP" ] && [ -d "$SB_TMP" ] && rm -rf "${SB_TMP:?}"
  [ -n "$LOCK_DIR" ] && [ -d "$LOCK_DIR" ] && rm -rf "${LOCK_DIR:?}"
}

# Move without clobbering; prints final destination.
safe_move() { # src dest_dir [suffix-tag]
  local src="$1" dd="$2" tag="${3:-}" base dest stem ext
  mkdir -p "$dd" || return 1
  base=$(basename "$src"); dest="$dd/$base"
  if [ -e "$dest" ]; then
    case "$base" in *.*) stem="${base%.*}"; ext=".${base##*.}" ;; *) stem="$base"; ext="" ;; esac
    [ -n "$tag" ] || tag="$(now_epoch)$RANDOM"
    dest="$dd/${stem}__${tag}${ext}"
    [ -e "$dest" ] && dest="$dd/${stem}__${tag}_$RANDOM${ext}"
  fi
  mv "$src" "$dest" || return 1
  printf '%s' "$dest"
}

# ----------------------------------------------------------------------------
# Share / mount handling
# ----------------------------------------------------------------------------
SHARE=""
resolve_mount() {
  SHARE=""
  if [ "$REQUIRE_MOUNT" != 1 ]; then
    [ -d "$SMB_MOUNT" ] && SHARE="$SMB_MOUNT"
    [ -n "$SHARE" ]; return
  fi
  local share_path mp
  share_path="${SMB_URL#smb://}"; share_path="/${share_path#*/}"     # /Audio-Pipeline
  # e.g. "//khanfahad@KhanServer.local/Audio-Pipeline on /Volumes/Audio-Pipeline (smbfs, ...)"
  mp=$(mount 2>/dev/null | grep -i "smbfs" | grep -iF "$share_path on " \
        | sed -E 's/^.* on (.*) \(smbfs.*$/\1/' | head -n 1)
  if [ -z "$mp" ] && [ "$AUTO_MOUNT" = 1 ] && command -v osascript >/dev/null 2>&1; then
    info "share not mounted; asking Finder to mount $SMB_URL"
    run_with_timeout 60 osascript -e "try" -e "mount volume \"$SMB_URL\"" -e "end try" >/dev/null 2>&1
    mp=$(mount 2>/dev/null | grep -i "smbfs" | grep -iF "$share_path on " \
          | sed -E 's/^.* on (.*) \(smbfs.*$/\1/' | head -n 1)
  fi
  [ -n "$mp" ] && [ -d "$mp" ] || return 1
  SHARE="$mp"
  # Re-home UGOS export if it was configured under the default mount point.
  case "$UGOS_EXPORT_DIR" in "$SMB_MOUNT"/*) UGOS_EXPORT_DIR="$SHARE/${UGOS_EXPORT_DIR#"$SMB_MOUNT"/}" ;; esac
  return 0
}

# ----------------------------------------------------------------------------
# Optional USB offload directly from the recorder
# ----------------------------------------------------------------------------
usb_offload() {
  [ "$USB_OFFLOAD_ENABLED" = 1 ] || return 0
  local src="$USB_RECORDER_VOLUME"
  [ -n "$USB_RECORDER_SUBDIR" ] && src="$src/$USB_RECORDER_SUBDIR"
  [ -d "$src" ] || { info "USB recorder not present at $src"; return 0; }
  local ledger="$SB_STATE_DIR/usb-copied.tsv" list="$SB_TMP/usb.list" f rel key dst dstdir copied=0
  touch "$ledger"
  find "$src" -maxdepth "$INBOX_MAX_DEPTH" -type f ! -name '.*' 2>/dev/null | sort >"$list"
  while IFS= read -r f; do
    is_audio "$f" || continue
    rel="${f#"$src"/}"
    key="$rel|$(file_size "$f")|$(file_mtime "$f")"
    if grep -qxF -- "$key" "$ledger"; then continue; fi
    dstdir="$INBOX/$(dirname "$rel")"; [ "$(dirname "$rel")" = "." ] && dstdir="$INBOX"
    mkdir -p "$dstdir" || continue
    dst="$dstdir/$(basename "$rel")"
    [ -e "$dst" ] && { printf '%s\n' "$key" >>"$ledger"; continue; }
    if cp -p "$f" "$dstdir/.incoming-$(basename "$rel").part" && cmp -s "$f" "$dstdir/.incoming-$(basename "$rel").part"; then
      mv "$dstdir/.incoming-$(basename "$rel").part" "$dst"
      printf '%s\n' "$key" >>"$ledger"
      copied=$((copied + 1))
      if [ "$USB_DELETE_AFTER_COPY" = 1 ]; then rm -f "$f"; fi
    else
      rm -f "$dstdir/.incoming-$(basename "$rel").part"
      warn "USB copy failed/verify mismatch; will retry next run"
    fi
  done <"$list"
  [ "$copied" -gt 0 ] && info "USB offload: copied $copied recording(s) to inbox"
  return 0
}

# ----------------------------------------------------------------------------
# Inbox scan: clinical guard + claim
# ----------------------------------------------------------------------------
DRY_RUN=0
CLAIMED=0
HELD=0
scan_inbox() {
  local list="$SB_TMP/inbox.list" f rel now age sz dest
  now=$(now_epoch)
  find "$INBOX" -mindepth 1 -maxdepth "$INBOX_MAX_DEPTH" -type f ! -name '.*' 2>/dev/null | sort >"$list"
  while IFS= read -r f; do
    rel="${f#"$INBOX"/}"
    case "/$rel" in */.*) continue ;; esac            # anything inside hidden dirs
    is_audio "$f" || continue
    sz=$(file_size "$f" 2>/dev/null || echo 0)
    age=$(( now - $(file_mtime "$f" 2>/dev/null || echo "$now") ))
    if [ "$sz" -eq 0 ] || [ "$age" -lt "$MIN_FILE_AGE_SEC" ]; then
      if is_clinical "$rel" "$f"; then info "skip (still arriving): $(redact "$rel")"
      else info "skip (still arriving, age ${age}s): $rel"; fi
      continue
    fi
    if is_clinical "$rel" "$f"; then
      if [ "$DRY_RUN" = 1 ]; then echo "DRY-RUN clinical-hold: $(redact "$rel")"; HELD=$((HELD + 1)); continue; fi
      local hd; hd="$HOLD/$(dirname "$rel")"; [ "$(dirname "$rel")" = "." ] && hd="$HOLD"
      if dest=$(safe_move "$f" "$hd"); then
        [ -e "$f$CLINICAL_MARKER_SUFFIX" ] && mv "$f$CLINICAL_MARKER_SUFFIX" "$dest$CLINICAL_MARKER_SUFFIX" 2>/dev/null
        HELD=$((HELD + 1))
        info "CLINICAL GUARD: $(redact "$rel") moved to $CLINICAL_HOLD_DIRNAME (not transcribed, not persisted, not logged to Obsidian)"
      else
        error "CLINICAL GUARD: could not move $(redact "$rel") to hold; leaving in inbox untouched"
      fi
      continue
    fi
    if [ "$MAX_FILES_PER_RUN" -gt 0 ] && [ "$CLAIMED" -ge "$MAX_FILES_PER_RUN" ]; then break; fi
    if [ "$DRY_RUN" = 1 ]; then echo "DRY-RUN claim: $rel"; CLAIMED=$((CLAIMED + 1)); continue; fi
    if dest=$(safe_move "$f" "$PROCESSING"); then
      # Remember the original relative path (folder tags matter downstream).
      printf '%s\n' "$rel" >"$SB_STATE_DIR/origin/$(basename "$dest").origin"
      CLAIMED=$((CLAIMED + 1))
      info "claimed: $rel"
    else
      error "could not claim $rel"
    fi
  done <"$list"
}

# ----------------------------------------------------------------------------
# Recording metadata
# ----------------------------------------------------------------------------
# Sets REC_DATE (YYYY-MM-DD) and REC_TIME (HH:MM) from filename or mtime.
derive_datetime() { # abs path
  local name parsed mt
  name=$(basename "$1")
  parsed=$(printf '%s' "$name" | sed -nE \
    's/^(.*[^0-9])?(20[0-9]{2})[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12][0-9]|3[01])([-_ T.]?([01][0-9]|2[0-3])[-_:.]?([0-5][0-9])([-_:.]?[0-5][0-9])?)?([^0-9].*)?$/\2-\3-\4 \6:\7/p')
  mt=$(file_mtime "$1" 2>/dev/null || now_epoch)
  if [ -n "$parsed" ]; then
    REC_DATE="${parsed%% *}"; REC_TIME="${parsed#* }"
    [ "$REC_TIME" = ":" ] && REC_TIME=$(epoch_fmt "$mt" '%H:%M')
  else
    REC_DATE=$(epoch_fmt "$mt" '%Y-%m-%d'); REC_TIME=$(epoch_fmt "$mt" '%H:%M')
  fi
}
detect_speakers() { # transcript file -> "A, B"
  sed -nE "s/^[[:space:]]*(\[[^]]*\][[:space:]]*)?(Speaker[ _]?[0-9]+|SPEAKER_[0-9]+|[A-Z][A-Za-z0-9._'-]{0,30}( [A-Z][A-Za-z0-9._'-]{0,30})?)[[:space:]]*:.*/\2/p" "$1" \
    | awk '!seen[$0]++' | head -n 12 | paste -sd ',' - | sed 's/,/, /g'
}

engine_model() { case "$1" in whisperkit) printf '%s' "$MW_MODEL_WHISPERKIT" ;; qwen3) printf '%s' "$MW_MODEL_QWEN3" ;; *) return 1 ;; esac; }
choose_engine() { # origin-rel
  if [ -n "$ASR_BILINGUAL_ENGINE" ] && has_token_tag "$1" "$BILINGUAL_TAGS"; then
    printf '%s' "$ASR_BILINGUAL_ENGINE"
  else
    printf '%s' "$ASR_ENGINE"
  fi
}
other_engine() { [ "$1" = whisperkit ] && printf qwen3 || printf whisperkit; }

clean_transcript() { # in out : strip ANSI + CR, drop trailing blank lines
  local esc; esc=$(printf '\033')
  sed -e "s/${esc}\[[0-9;?]*[A-Za-z]//g" -e 's/\r$//' "$1" | awk '{l[NR]=$0} END{n=NR; while(n>0 && l[n] ~ /^[[:space:]]*$/) n--; for(i=1;i<=n;i++) print l[i]}' >"$2"
}

# ----------------------------------------------------------------------------
# Transcription
# ----------------------------------------------------------------------------
LAST_ASR_DETAIL=""
# mw_transcribe engine audio outfile persist(0|1)
mw_transcribe() {
  local engine="$1" audio="$2" out="$3" persist="$4" model raw err rc
  assert_not_clinical "$audio" || return 3
  model=$(engine_model "$engine") || { error "unknown engine $engine"; return 2; }
  case "$(lower "$model")" in *parakeet*) error "refusing Parakeet model"; return 2 ;; esac
  if [ ! -x "$MW_BIN" ]; then warn "mw not found/executable at $MW_BIN"; LAST_ASR_DETAIL="mw missing"; return 127; fi
  local -a args
  args=("$MW_SUBCOMMAND")
  local a
  for a in $MW_BASE_ARGS; do args[${#args[@]}]="$a"; done
  if [ -n "$MW_MODEL_FLAG" ] && [ -n "$model" ]; then args[${#args[@]}]="$MW_MODEL_FLAG"; args[${#args[@]}]="$model"; fi
  if [ "$persist" = 1 ] && [ -n "$MW_PERSIST_FLAG" ]; then args[${#args[@]}]="$MW_PERSIST_FLAG"; fi
  raw="$SB_TMP/mw.$engine.out"; err="$SB_TMP/mw.$engine.err"; : >"$raw"
  if [ -n "$MW_OUTPUT_FLAG" ]; then args[${#args[@]}]="$MW_OUTPUT_FLAG"; args[${#args[@]}]="$raw"; fi
  args[${#args[@]}]="$audio"
  local t0 t1; t0=$(now_epoch)
  if [ -n "$MW_OUTPUT_FLAG" ]; then
    run_with_timeout "$MW_TIMEOUT_SEC" "$MW_BIN" "${args[@]}" >"$SB_TMP/mw.$engine.stdout" 2>"$err"; rc=$?
  else
    run_with_timeout "$MW_TIMEOUT_SEC" "$MW_BIN" "${args[@]}" >"$raw" 2>"$err"; rc=$?
  fi
  t1=$(now_epoch); LAST_ASR_SECONDS=$((t1 - t0))
  if [ "$rc" -eq 124 ]; then LAST_ASR_DETAIL="mw timed out after ${MW_TIMEOUT_SEC}s"; warn "$LAST_ASR_DETAIL"; return 124; fi
  if [ "$rc" -ne 0 ]; then LAST_ASR_DETAIL="mw exit $rc: $(tail -n 3 "$err" 2>/dev/null | tr '\n' ' ')"; warn "$LAST_ASR_DETAIL"; return "$rc"; fi
  clean_transcript "$raw" "$out"
  if ! trim_file_ws "$out"; then LAST_ASR_DETAIL="mw produced an empty transcript"; warn "$LAST_ASR_DETAIL"; return 65; fi
  LAST_ASR_DETAIL="mw/$engine ($model)"
  return 0
}

# whisper_transcribe audio outfile
whisper_transcribe() {
  local audio="$1" out="$2" base wav rc
  assert_not_clinical "$audio" || return 3
  if [ ! -x "$WHISPER_CLI_BIN" ]; then error "fallback whisper-cli not found at $WHISPER_CLI_BIN"; return 127; fi
  if [ ! -f "$WHISPER_MODEL" ]; then error "fallback model missing: $WHISPER_MODEL"; return 2; fi
  if [ ! -f "$WHISPER_VAD_MODEL" ]; then error "Silero VAD model missing: $WHISPER_VAD_MODEL"; return 2; fi
  wav="$SB_TMP/fallback-16k.wav"; rm -f "$wav"
  if command -v ffmpeg >/dev/null 2>&1; then
    run_with_timeout 600 ffmpeg -nostdin -y -loglevel error -i "$audio" -ar 16000 -ac 1 -c:a pcm_s16le "$wav" >/dev/null 2>&1
  elif command -v afconvert >/dev/null 2>&1; then
    run_with_timeout 600 afconvert -f WAVE -d LEI16@16000 -c 1 "$audio" "$wav" >/dev/null 2>&1
  fi
  [ -s "$wav" ] || { warn "audio conversion unavailable/failed; passing original file to whisper-cli"; wav="$audio"; }
  base="$SB_TMP/fallback"; rm -f "$base.txt"
  local t0; t0=$(now_epoch)
  run_with_timeout "$WHISPER_TIMEOUT_SEC" "$WHISPER_CLI_BIN" \
    -m "$WHISPER_MODEL" -f "$wav" -l "$WHISPER_LANGUAGE" -t "$WHISPER_THREADS" \
    --vad --vad-model "$WHISPER_VAD_MODEL" -otxt -of "$base" -np \
    >"$SB_TMP/whisper.stdout" 2>"$SB_TMP/whisper.stderr"; rc=$?
  LAST_ASR_SECONDS=$(( $(now_epoch) - t0 ))
  if [ "$rc" -eq 124 ]; then LAST_ASR_DETAIL="whisper-cli timed out"; error "$LAST_ASR_DETAIL"; return 124; fi
  if [ "$rc" -ne 0 ]; then LAST_ASR_DETAIL="whisper-cli exit $rc: $(tail -n 3 "$SB_TMP/whisper.stderr" | tr '\n' ' ')"; error "$LAST_ASR_DETAIL"; return "$rc"; fi
  [ -f "$base.txt" ] || { LAST_ASR_DETAIL="whisper-cli wrote no .txt"; error "$LAST_ASR_DETAIL"; return 66; }
  clean_transcript "$base.txt" "$out"
  trim_file_ws "$out" || { LAST_ASR_DETAIL="whisper-cli produced an empty transcript"; error "$LAST_ASR_DETAIL"; return 65; }
  LAST_ASR_DETAIL="whisper-cli fallback ($(basename "$WHISPER_MODEL") + Silero VAD)"
  return 0
}

# transcribe audio engine outfile -> sets ENGINE_USED; persists only primary mw run
transcribe() {
  local audio="$1" engine="$2" out="$3" rc
  ENGINE_USED=""; SB_GUARD_TRIPPED=0
  mw_transcribe "$engine" "$audio" "$out" 1; rc=$?
  if [ "$SB_GUARD_TRIPPED" = 1 ]; then return 3; fi
  if [ "$rc" -eq 0 ]; then ENGINE_USED="$LAST_ASR_DETAIL"; return 0; fi
  warn "primary ASR failed ($LAST_ASR_DETAIL); falling back to whisper-cli + Silero VAD"
  whisper_transcribe "$audio" "$out"; rc=$?
  if [ "$SB_GUARD_TRIPPED" = 1 ]; then return 3; fi
  if [ "$rc" -eq 0 ]; then ENGINE_USED="$LAST_ASR_DETAIL"; return 0; fi
  [ "$rc" -eq 3 ] && rc=1     # 3 is reserved for "guard refused"
  return "$rc"
}

ab_test() { # audio primary_engine primary_transcript sha
  [ "$ASR_AB_TEST" = 1 ] || return 0
  local audio="$1" pe="$2" ptx="$3" sha="$4" se d dir tsv out rc pch sch pa sa
  se=$(other_engine "$pe")
  d=$(date +%Y-%m-%d); dir="$SB_STATE_DIR/ab-tests/$d"; mkdir -p "$dir"
  tsv="$SB_STATE_DIR/ab-tests/ab-results.tsv"
  [ -f "$tsv" ] || printf 'timestamp\tsha12\tfile\tprimary\tsecondary\tsecondary_rc\tsecondary_secs\tprimary_chars\tsecondary_chars\tprimary_arabic\tsecondary_arabic\n' >"$tsv"
  out="$dir/$(basename "$audio").$se.txt"
  cp "$ptx" "$dir/$(basename "$audio").$pe.txt"
  mw_transcribe "$se" "$audio" "$out" 0; rc=$?      # never --persist the B side
  pch=$(wc -c <"$ptx" | tr -d ' '); sch=0; [ -f "$out" ] && sch=$(wc -c <"$out" | tr -d ' ')
  pa=no; has_arabic_file "$ptx" && pa=yes; sa=no; [ -f "$out" ] && has_arabic_file "$out" && sa=yes
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$(date '+%Y-%m-%dT%H:%M:%S')" "$(printf '%s' "$sha" | cut -c1-12)" \
    "$(basename "$audio")" "$pe" "$se" "$rc" "${LAST_ASR_SECONDS:-0}" "$pch" "$sch" "$pa" "$sa" >>"$tsv"
  info "A/B: $pe vs $se (rc=$rc) saved to $dir"
  return 0
}

content_is_clinical() { # transcript
  [ "$CLINICAL_CONTENT_SCAN" = 1 ] || return 1
  LC_ALL="$SB_TOOL_LOCALE" LANG="$SB_TOOL_LOCALE" grep -Eiqw -- "$CLINICAL_CONTENT_PATTERNS" "$1"
}

# ----------------------------------------------------------------------------
# Summarization (Ollama)
# ----------------------------------------------------------------------------
build_prompt() { # transcript_part out date source engine speakers part
  SB_P_DATE="$3" SB_P_SOURCE="$4" SB_P_ENGINE="$5" SB_P_SPEAKERS="$6" SB_P_PART="$7" SB_P_ME="$SPEAKER_ME" \
  awk -v tfile="$1" '
    {
      if (index($0, "{{TRANSCRIPT}}") > 0) {
        while ((getline line < tfile) > 0) print line
        close(tfile); next
      }
      gsub(/\{\{DATE\}\}/, ENVIRON["SB_P_DATE"])
      gsub(/\{\{SOURCE\}\}/, ENVIRON["SB_P_SOURCE"])
      gsub(/\{\{ENGINE\}\}/, ENVIRON["SB_P_ENGINE"])
      gsub(/\{\{SPEAKERS\}\}/, ENVIRON["SB_P_SPEAKERS"])
      gsub(/\{\{PART\}\}/, ENVIRON["SB_P_PART"])
      gsub(/\{\{SPEAKER_ME\}\}/, ENVIRON["SB_P_ME"])
      print
    }' "$PROMPT_TEMPLATE" >"$2"
}

clean_llm_output() { # in out
  local esc; esc=$(printf '\033')
  sed -e "s/${esc}\[[0-9;?]*[A-Za-z]//g" -e 's/\r$//' "$1" | awk '
    /<think>/              { inthink=1 }
    inthink && /<\/think>/ { inthink=0; next }
    inthink                { next }
    /^Thinking\.\.\.[[:space:]]*$/          { inthink2=1; next }
    inthink2 && /^\.\.\.done thinking\.?[[:space:]]*$/ { inthink2=0; next }
    inthink2               { next }
    /^[[:space:]]*```/     { next }
    {
      if ($0 ~ /^#{1,2} /) sub(/^#+ /, "### ")
      if (!started && $0 ~ /^[[:space:]]*$/) next
      started=1; print
    }' >"$2"
}
summary_valid() { grep -q '^### Summary' "$1" && grep -q '^### Action Items' "$1"; }

ARABIC_WARNING=0
# ollama_summarize_part prompt out has_arabic(0|1)
ollama_summarize_part() {
  local prompt="$1" out="$2" want_ar="$3" try=1 rc raw="$SB_TMP/ollama.raw" cleaned="$SB_TMP/ollama.clean" best=""
  if [ ! -x "$OLLAMA_BIN" ]; then error "ollama not found at $OLLAMA_BIN"; return 127; fi
  while [ "$try" -le "$OLLAMA_RETRIES" ]; do
    local -a oargs; oargs=(run "$OLLAMA_MODEL")
    local a; for a in $OLLAMA_RUN_ARGS; do oargs[${#oargs[@]}]="$a"; done
    run_with_timeout "$OLLAMA_TIMEOUT_SEC" --stdin "$prompt" "$OLLAMA_BIN" "${oargs[@]}" >"$raw" 2>"$SB_TMP/ollama.err"; rc=$?
    if [ "$rc" -eq 0 ]; then
      clean_llm_output "$raw" "$cleaned"
      if summary_valid "$cleaned"; then
        if [ "$want_ar" = 1 ] && ! has_arabic_file "$cleaned"; then
          warn "ollama attempt $try/$OLLAMA_RETRIES dropped the Arabic script; retrying"
          cp "$cleaned" "$SB_TMP/ollama.best"; best="$SB_TMP/ollama.best"
        else
          cp "$cleaned" "$out"; return 0
        fi
      else
        warn "ollama attempt $try/$OLLAMA_RETRIES returned malformed output (missing required headings)"
      fi
    elif [ "$rc" -eq 124 ]; then
      warn "ollama attempt $try/$OLLAMA_RETRIES timed out after ${OLLAMA_TIMEOUT_SEC}s"
    else
      warn "ollama attempt $try/$OLLAMA_RETRIES failed (exit $rc): $(tail -n 2 "$SB_TMP/ollama.err" 2>/dev/null | tr '\n' ' ')"
    fi
    if [ "$try" -lt "$OLLAMA_RETRIES" ] && [ "$OLLAMA_RETRY_DELAY_SEC" -gt 0 ]; then sleep $((OLLAMA_RETRY_DELAY_SEC * try)); fi
    try=$((try + 1))
  done
  if [ -n "$best" ]; then
    # Structurally valid but the Arabic was dropped. Keep it with a warning.
    # The full verbatim transcript (Arabic intact) is attached to the note anyway.
    cp "$best" "$out"; ARABIC_WARNING=1; return 0
  fi
  return 1
}

split_transcript() { # file maxchars outprefix -> prints number of parts
  awk -v max="$2" -v pre="$3" '
    BEGIN { part=1; n=0; f=pre part }
    { len=length($0)+1
      if (n > 0 && n + len > max) { close(f); part++; f=pre part; n=0 }
      print > f; n += len }
    END { print part }' "$1"
}

# summarize transcript out date source engine
summarize() {
  local tx="$1" out="$2" date="$3" src="$4" engine="$5" speakers chars parts i want_ar
  ARABIC_WARNING=0
  speakers=$(detect_speakers "$tx"); [ -n "$speakers" ] || speakers="none detected"
  chars=$(wc -c <"$tx" | tr -d ' ')
  if [ "$chars" -le "$OLLAMA_MAX_CHARS" ]; then
    want_ar=0; has_arabic_file "$tx" && want_ar=1
    build_prompt "$tx" "$SB_TMP/prompt.1" "$date" "$src" "$engine" "$speakers" "1 of 1"
    ollama_summarize_part "$SB_TMP/prompt.1" "$out" "$want_ar" || return 1
    return 0
  fi
  parts=$(split_transcript "$tx" "$OLLAMA_MAX_CHARS" "$SB_TMP/txpart.")
  info "long transcript ($chars bytes): summarizing in $parts parts"
  : >"$out"
  i=1
  while [ "$i" -le "$parts" ]; do
    want_ar=0; has_arabic_file "$SB_TMP/txpart.$i" && want_ar=1
    build_prompt "$SB_TMP/txpart.$i" "$SB_TMP/prompt.$i" "$date" "$src" "$engine" "$speakers" "$i of $parts"
    ollama_summarize_part "$SB_TMP/prompt.$i" "$SB_TMP/sum.$i" "$want_ar" || return 1
    if [ "$i" -eq 1 ]; then
      awk '/^### Title/{t=1;print;next} t&&/^### /{exit} t{print}' "$SB_TMP/sum.1" >>"$out"
    fi
    printf '\n### Part %s of %s\n\n' "$i" "$parts" >>"$out"
    awk '/^### Title/{skip=1;next} skip&&/^### /{skip=0} skip{next} {sub(/^### /,"#### ")} {print}' "$SB_TMP/sum.$i" >>"$out"
    i=$((i + 1))
  done
  return 0
}

# ----------------------------------------------------------------------------
# Writers: Obsidian daily note + UGOS .txt
# ----------------------------------------------------------------------------
extract_title() { # summary -> title line
  awk '/^### Title/{t=1;next} t&&/^### /{exit} t&&NF{print;exit}' "$1" | sed -E 's/^[-*#[:space:]]+//; s/[[:space:]]+$//'
}
summary_body() { # summary -> without Title section
  awk '/^### Title/{skip=1;next} skip&&/^### /{skip=0} !skip{print}' "$1"
}

# write_outputs sha audio summary(or "") transcript date time engine status
write_outputs() {
  local sha="$1" audio="$2" summary="$3" tx="$4" d="$5" tm="$6" engine="$7" status="$8"
  local name title speakers note entry vault ugos_txt base hhmm
  assert_not_clinical "$audio" || return 3
  name=$(basename "$audio")
  vault=$(dirname "$OBSIDIAN_VOICE_LOG_DIR")
  if [ ! -d "$vault" ]; then error "Obsidian vault folder not found: $vault (is the vault created/synced?)"; return 1; fi
  mkdir -p "$OBSIDIAN_VOICE_LOG_DIR" || return 1
  note="$OBSIDIAN_VOICE_LOG_DIR/$d.md"
  speakers=$(detect_speakers "$tx"); [ -n "$speakers" ] || speakers="not detected"
  title=""; [ -n "$summary" ] && title=$(extract_title "$summary")
  [ -n "$title" ] || title="${name%.*}"

  if [ -f "$note" ] && grep -qF "<!-- sb-id:$sha -->" "$note"; then
    info "note already contains $name; not appending again"
  else
    entry="$SB_TMP/entry.md"
    {
      printf '\n---\n<!-- sb-id:%s -->\n## %s · %s\n\n' "$sha" "$tm" "$title"
      printf '> [!info] Recording\n> **File:** `%s` · **Engine:** %s · **Processed:** %s\n> **Speakers:** %s\n\n' \
        "$name" "$engine" "$(date '+%Y-%m-%d %H:%M')" "$speakers"
      if [ "$status" = ok ]; then
        if [ "$ARABIC_WARNING" = 1 ]; then
          printf '> [!warning] The summarizer did not reproduce the Arabic script. Use the verbatim transcript below as the source of truth.\n\n'
        fi
        summary_body "$summary"
        printf '\n'
      else
        printf '> [!warning] Summary unavailable\n> Ollama summarization failed after %s attempts. The verbatim transcript is below. Re-summarize manually if needed.\n\n' "$MAX_JOB_ATTEMPTS"
      fi
      if [ "$INCLUDE_FULL_TRANSCRIPT" = 1 ]; then
        printf '> [!quote]- Full transcript (verbatim)\n'
        awk '{ if ($0 ~ /^[[:space:]]*$/) print ">"; else print "> " $0 }' "$tx"
        printf '\n'
      fi
    } >"$entry"
    if [ ! -f "$note" ]; then
      {
        printf -- '---\ndate: %s\ntype: voice-log\ntags:\n  - voice-log\n---\n# Voice Log · %s\n' "$d" "$d"
      } >"$SB_TMP/header.md"
      mv "$SB_TMP/header.md" "$note" || return 1
    fi
    cat "$entry" >>"$note" || return 1
    info "Obsidian: appended '$title' to $(basename "$note")"
  fi

  # --- UGOS Pro (Uliya) Knowledge Base: plain UTF-8 text, no Markdown ---
  if [ -n "$UGOS_EXPORT_DIR" ]; then
    mkdir -p "$UGOS_EXPORT_DIR" || { error "cannot create UGOS export dir"; return 1; }
    hhmm=$(printf '%s' "$tm" | tr -d ':')
    base="${name%.*}"
    ugos_txt="$UGOS_EXPORT_DIR/${d}_${hhmm}_${base}.txt"
    {
      printf 'SecondBrain Voice Log\n'
      printf 'Title: %s\nDate: %s %s\nSource file: %s\nEngine: %s\nSpeakers: %s\nRecording ID: %s\n\n' \
        "$title" "$d" "$tm" "$name" "$engine" "$speakers" "$(printf '%s' "$sha" | cut -c1-16)"
      if [ "$status" = ok ]; then
        summary_body "$summary" | md_to_text | awk 'NF||started{started=1;print}' 
        printf '\n'
      else
        printf 'SUMMARY\n\nSummary unavailable (summarizer failed). See transcript.\n\n'
      fi
      printf 'FULL TRANSCRIPT\n\n'
      cat "$tx"
      printf '\n'
    } >"$SB_TMP/ugos.txt"
    mv "$SB_TMP/ugos.txt" "$ugos_txt" || { cp "$SB_TMP/ugos.txt" "$ugos_txt" || return 1; }
    info "UGOS: wrote $(basename "$ugos_txt")"
  fi
  return 0
}
md_to_text() {
  sed -E \
    -e 's/^#{1,6} +(.*)$/\1/' \
    -e 's/^([[:space:]]*)[-*] \[[ xX]\] /\1- /' \
    -e 's/\*\*([^*]*)\*\*/\1/g' \
    -e 's/__([^_]*)__/\1/g' \
    -e 's/`([^`]*)`/\1/g' \
    -e 's/^> ?\[![a-zA-Z]+\][-+]? ?//' \
    -e 's/^> ?//' \
    -e 's/(^|[[:space:]])#([A-Za-z0-9][A-Za-z0-9_-]*)/\1\2/g' \
    -e 's/\[\[([^]|]*\|)?([^]]*)\]\]/\2/g'
}

# ----------------------------------------------------------------------------
# Per-recording job
# ----------------------------------------------------------------------------
FAILED_JOBS=0
DONE_JOBS=0
job_fail_or_retry() { # audio jobdir attempts reason
  local audio="$1" jobdir="$2" attempts="$3" reason="$4" dest
  if [ "$attempts" -ge "$MAX_JOB_ATTEMPTS" ]; then
    dest=$(safe_move "$audio" "$FAILED") || dest="(move failed)"
    { printf 'file: %s\nfailed_at: %s\nattempts: %s\nreason: %s\n' "$(basename "$audio")" "$(date '+%Y-%m-%dT%H:%M:%S%z')" "$attempts" "$reason"
      [ -f "$jobdir/history.log" ] && cat "$jobdir/history.log"; } >"$dest.error.txt" 2>/dev/null
    rm -f "$SB_STATE_DIR/origin/$(basename "$audio").origin"
    error "giving up on $(basename "$audio") after $attempts attempt(s): $reason -> $FAILED_DIRNAME"
    notify "SecondBrain Voice" "A recording failed after $attempts attempts; moved to $FAILED_DIRNAME."
  else
    warn "job failed for $(basename "$audio") (attempt $attempts/$MAX_JOB_ATTEMPTS): $reason; will retry next run"
  fi
  printf '%s attempt %s: %s\n' "$(date '+%Y-%m-%dT%H:%M:%S')" "$attempts" "$reason" >>"$jobdir/history.log" 2>/dev/null
  FAILED_JOBS=$((FAILED_JOBS + 1))
}

hold_clinical_from_processing() { # audio jobdir why
  local audio="$1" jobdir="$2"
  safe_move "$audio" "$HOLD" >/dev/null || error "could not move $(redact "$audio") to clinical hold"
  if [ -n "$jobdir" ]; then rm -rf "${jobdir:?}"; fi
  rm -f "$SB_STATE_DIR/origin/$(basename "$audio").origin"
  HELD=$((HELD + 1))
  info "CLINICAL GUARD ($3): $(redact "$(basename "$audio")") moved to $CLINICAL_HOLD_DIRNAME; transcript discarded; nothing written to Obsidian/UGOS"
}

process_one() { # audio in 02-Processing
  local audio="$1" name sha jobdir attempts engine tx summary status origin_file
  name=$(basename "$audio")
  origin_file="$SB_STATE_DIR/origin/$name.origin"
  SB_JOB_ORIGIN_REL="$name"; [ -f "$origin_file" ] && SB_JOB_ORIGIN_REL=$(cat "$origin_file")
  SB_JOB_CLINICAL=0

  # Defense in depth: re-check before any work.
  if is_clinical "$SB_JOB_ORIGIN_REL" "$audio" || is_clinical "$name" "$audio"; then
    SB_JOB_CLINICAL=1
    hold_clinical_from_processing "$audio" "" "pre-transcription recheck"
    return 0
  fi

  sha=$(sha256_file "$audio") || { error "cannot hash $name"; FAILED_JOBS=$((FAILED_JOBS + 1)); return 1; }
  jobdir="$SB_STATE_DIR/jobs/$sha"; mkdir -p "$jobdir"
  if awk -F'\t' -v s="$sha" '$1==s{f=1} END{exit !f}' "$SB_STATE_DIR/processed.tsv" 2>/dev/null; then
    derive_datetime "$audio"
    safe_move "$audio" "$ARCHIVE/$REC_DATE" "dup$(printf '%s' "$sha" | cut -c1-8)" >/dev/null
    rm -rf "${jobdir:?}"; rm -f "$origin_file"
    info "duplicate recording $name (already processed); archived without re-processing"
    return 0
  fi

  attempts=$(( $(cat "$jobdir/attempts" 2>/dev/null || echo 0) + 1 ))
  echo "$attempts" >"$jobdir/attempts"
  derive_datetime "$audio"
  info "processing $name (date $REC_DATE $REC_TIME, attempt $attempts/$MAX_JOB_ATTEMPTS)"

  tx="$jobdir/transcript.txt"
  if trim_file_ws "$tx" && [ -f "$jobdir/engine" ]; then
    ENGINE_USED=$(cat "$jobdir/engine")
    info "reusing cached transcript ($ENGINE_USED); not re-running ASR"
  else
    engine=$(choose_engine "$SB_JOB_ORIGIN_REL")
    transcribe "$audio" "$engine" "$tx.tmp"; local rc=$?
    if [ "$SB_GUARD_TRIPPED" = 1 ]; then hold_clinical_from_processing "$audio" "$jobdir" "sink guard"; return 0; fi
    if [ "$rc" -ne 0 ]; then
      rm -f "$tx.tmp"
      job_fail_or_retry "$audio" "$jobdir" "$attempts" "transcription failed (primary: mw; fallback: whisper-cli): $LAST_ASR_DETAIL"
      return 1
    fi
    mv "$tx.tmp" "$tx"; printf '%s' "$ENGINE_USED" >"$jobdir/engine"
    info "transcribed with $ENGINE_USED"
    if content_is_clinical "$tx"; then
      SB_JOB_CLINICAL=1
      hold_clinical_from_processing "$audio" "$jobdir" "content scan"
      notify "SecondBrain Voice" "A recording looked clinical and was held (not written to Obsidian)."
      return 0
    fi
    case "$ENGINE_USED" in mw/*) ab_test "$audio" "$engine" "$tx" "$sha" ;; esac
  fi
  # Content scan again (cached transcripts from older config versions too).
  if content_is_clinical "$tx"; then
    SB_JOB_CLINICAL=1; hold_clinical_from_processing "$audio" "$jobdir" "content scan"; return 0
  fi

  summary="$jobdir/summary.md"; status=ok
  if ! trim_file_ws "$summary"; then
    if ! summarize "$tx" "$summary.tmp" "$REC_DATE" "$name" "$ENGINE_USED"; then
      rm -f "$summary.tmp"
      if [ "$attempts" -lt "$MAX_JOB_ATTEMPTS" ]; then
        job_fail_or_retry "$audio" "$jobdir" "$attempts" "summarization failed (ollama)"
        return 1
      fi
      warn "summarization failed on final attempt; writing transcript-only note for $name"
      status=summary_failed; summary=""
    else
      mv "$summary.tmp" "$summary"
      [ "$ARABIC_WARNING" = 1 ] && touch "$jobdir/arabic_warning"
    fi
  fi
  [ -f "$jobdir/arabic_warning" ] && ARABIC_WARNING=1

  SB_GUARD_TRIPPED=0
  if ! write_outputs "$sha" "$audio" "$summary" "$tx" "$REC_DATE" "$REC_TIME" "$ENGINE_USED" "$status"; then
    if [ "$SB_GUARD_TRIPPED" = 1 ]; then hold_clinical_from_processing "$audio" "$jobdir" "sink guard"; return 0; fi
    job_fail_or_retry "$audio" "$jobdir" "$attempts" "could not write Obsidian/UGOS outputs"
    return 1
  fi

  local dest
  dest=$(safe_move "$audio" "$ARCHIVE/$REC_DATE" "$(printf '%s' "$sha" | cut -c1-8)") || { error "archive move failed for $name"; }
  printf '%s\t%s\t%s\t%s\t%s\n' "$sha" "$REC_DATE" "$name" "$status" "${dest:-}" >>"$SB_STATE_DIR/processed.tsv"
  rm -rf "${jobdir:?}"; rm -f "$origin_file"
  DONE_JOBS=$((DONE_JOBS + 1))
  info "done: $name -> $ARCHIVE_DIRNAME/$REC_DATE ($status)"
  return 0
}

process_queue() {
  local list="$SB_TMP/processing.list" f
  find "$PROCESSING" -mindepth 1 -maxdepth 1 -type f ! -name '.*' 2>/dev/null | sort >"$list"
  while IFS= read -r f; do
    is_audio "$f" || continue
    process_one "$f"
  done <"$list"
}

# ----------------------------------------------------------------------------
# Doctor (preflight checks)
# ----------------------------------------------------------------------------
doctor() {
  local ok=0
  chk() { if [ "$1" = ok ]; then printf '  [ OK ] %s\n' "$2"; elif [ "$1" = warn ]; then printf '  [WARN] %s\n' "$2"; else printf '  [FAIL] %s\n' "$2"; ok=1; fi; }
  echo "secondbrain-voice $SB_VERSION doctor"
  echo "  config: $SB_CONFIG $( [ -f "$SB_CONFIG" ] && echo '(found)' || echo '(not found, using defaults)')"
  if validate_config 2>/dev/null; then chk ok "configuration valid (Parakeet blocked, clinical guard active)"; else chk fail "configuration invalid:"; printf '%s' "$CONFIG_ERRORS"; fi
  chk ok "bash $BASH_VERSION"
  [ -x "$MW_BIN" ] && chk ok "mw found: $MW_BIN" || chk fail "mw not found at $MW_BIN (MacWhisper Pro > Settings > CLI)"
  [ -x "$WHISPER_CLI_BIN" ] && chk ok "whisper-cli found: $WHISPER_CLI_BIN" || chk warn "fallback whisper-cli missing ($WHISPER_CLI_BIN): brew install whisper-cpp"
  [ -f "$WHISPER_MODEL" ] && chk ok "fallback model present" || chk warn "fallback model missing: $WHISPER_MODEL"
  [ -f "$WHISPER_VAD_MODEL" ] && chk ok "Silero VAD model present" || chk warn "Silero VAD model missing: $WHISPER_VAD_MODEL"
  if [ -x "$OLLAMA_BIN" ]; then
    chk ok "ollama found: $OLLAMA_BIN"
    if "$OLLAMA_BIN" list 2>/dev/null | awk 'NR>1{print $1}' | grep -q "^$OLLAMA_MODEL\(:latest\)\{0,1\}$"; then chk ok "ollama model '$OLLAMA_MODEL' present"
    else chk fail "ollama model '$OLLAMA_MODEL' not found (is Ollama running? run install.sh or: ollama create $OLLAMA_MODEL -f ollama/Modelfile)"; fi
  else chk fail "ollama not found at $OLLAMA_BIN"; fi
  if resolve_mount; then chk ok "share mounted at $SHARE"
    for d in "$INBOX_DIRNAME" "$PROCESSING_DIRNAME" "$ARCHIVE_DIRNAME"; do
      [ -d "$SHARE/$d" ] && [ -w "$SHARE/$d" ] && chk ok "  $d writable" || chk warn "  $d missing/not writable (created on first run)"
    done
  else chk warn "share not mounted ($SMB_URL); pipeline will no-op until it is"; fi
  [ -d "$(dirname "$OBSIDIAN_VOICE_LOG_DIR")" ] && chk ok "Obsidian vault folder exists" || chk fail "Obsidian vault folder missing: $(dirname "$OBSIDIAN_VOICE_LOG_DIR")"
  [ -f "$PROMPT_TEMPLATE" ] && chk ok "prompt template: $PROMPT_TEMPLATE" || chk fail "prompt template missing"
  return $ok
}

usage() {
  cat <<EOF
secondbrain-voice.sh $SB_VERSION: C19 -> NAS -> MacWhisper/whisper.cpp -> Ollama -> Obsidian

Usage: secondbrain-voice.sh [--once | --dry-run | --doctor | --version | --help]

  --once     process the inbox once (default; this is what launchd runs)
  --dry-run  show what would be claimed / held as clinical, change nothing
  --doctor   preflight checks (binaries, models, share, vault, config)

Env: SB_CONFIG (config file), SB_HOME, SB_STATE_DIR, SB_LOG_DIR, SB_VERBOSE=1
Exit: 0 ok/no-op, 1 at least one job failed (will retry), 78 config error
EOF
}

# ----------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------
main() {
  local mode=once
  while [ $# -gt 0 ]; do
    case "$1" in
      --once) mode=once ;;
      --dry-run) mode=once; DRY_RUN=1 ;;
      --doctor) mode=doctor ;;
      --version) echo "$SB_VERSION"; return 0 ;;
      -h|--help) usage; return 0 ;;
      *) echo "unknown option: $1" >&2; usage >&2; return 64 ;;
    esac
    shift
  done

  detect_userland
  mkdir -p "$SB_LOG_DIR" "$SB_STATE_DIR/jobs" "$SB_STATE_DIR/origin" "$SB_STATE_DIR/tmp" || { echo "cannot create state/log dirs" >&2; return 73; }
  LOG_FILE="$SB_LOG_DIR/secondbrain-voice.log"
  load_config || return $EX_CONFIG
  rotate_log
  SB_TMP=$(mktemp -d "$SB_STATE_DIR/tmp/run.XXXXXX") || return 73

  if [ "$mode" = doctor ]; then doctor; local r=$?; rm -rf "${SB_TMP:?}"; return $r; fi

  if ! validate_config; then
    notify "SecondBrain Voice" "Configuration error, see the log."
    rm -rf "${SB_TMP:?}"; return $EX_CONFIG
  fi

  if ! acquire_lock; then rm -rf "${SB_TMP:?}"; return $EX_OK; fi
  trap cleanup EXIT
  trap 'warn "interrupted"; exit 130' INT TERM

  info "run start (v$SB_VERSION, pid $$, engine=$ASR_ENGINE, ab=$ASR_AB_TEST)"
  if ! resolve_mount; then
    info "share $SMB_URL not mounted; nothing to do"
    return $EX_OK
  fi
  INBOX="$SHARE/$INBOX_DIRNAME"
  PROCESSING="$SHARE/$PROCESSING_DIRNAME"
  ARCHIVE="$SHARE/$ARCHIVE_DIRNAME"
  FAILED="$SHARE/$FAILED_DIRNAME"
  HOLD="$SHARE/$CLINICAL_HOLD_DIRNAME"
  if [ ! -d "$INBOX" ]; then
    warn "inbox $INBOX does not exist; check SMB_MOUNT/INBOX_DIRNAME"
    return $EX_OK
  fi
  mkdir -p "$PROCESSING" "$ARCHIVE" "$FAILED" "$HOLD" || { error "cannot create pipeline folders on share"; return $EX_JOBFAIL; }

  usb_offload
  scan_inbox
  if [ "$DRY_RUN" = 1 ]; then
    info "dry run: would claim $CLAIMED, hold $HELD"
    return $EX_OK
  fi
  process_queue

  info "run end: done=$DONE_JOBS failed=$FAILED_JOBS clinical_held=$HELD claimed=$CLAIMED"
  [ "$DONE_JOBS" -gt 0 ] && notify "SecondBrain Voice" "$DONE_JOBS recording(s) added to the Voice Log."
  [ "$HELD" -gt 0 ] && notify "SecondBrain Voice" "$HELD recording(s) held as clinical (not processed)."
  [ "$FAILED_JOBS" -gt 0 ] && return $EX_JOBFAIL
  return $EX_OK
}

if [ "${SB_SOURCE_ONLY:-0}" != 1 ]; then
  main "$@"
  exit $?
fi
