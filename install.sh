#!/bin/bash
# SPDX-License-Identifier: MIT
# Tenth Legion: install, update and uninstall in one command. No sudo, no change outside the two folders and the background job below.
#
#   curl -fsSL https://raw.githubusercontent.com/YC11Hou/tenth-legion/main/install.sh | bash                      install, or update
#   curl -fsSL https://raw.githubusercontent.com/YC11Hou/tenth-legion/main/install.sh | bash -s -- --uninstall    remove, keep your data
#   ... --uninstall --delete-data    remove everything, after you type DELETE (--yes answers for you)
#
# What it puts on the Mac:
#   ~/.tenth-legion/app                        the program, a git clone; running this again updates it
#   ~/.tenth-legion/data                       your settings, chats and memory; an update never touches it
#   ~/Library/LaunchAgents/ai.tenthlegion.bot.plist the background job that keeps it running
#
# Everything is inside functions and the last line starts it, so a download cut short runs nothing.
set -euo pipefail

# TENTHLEGION_REPO: install from a fork or a local copy.
REPO="${TENTHLEGION_REPO:-https://github.com/YC11Hou/tenth-legion.git}"
LINE="curl -fsSL https://raw.githubusercontent.com/YC11Hou/tenth-legion/main/install.sh | bash"
BASE="$HOME/.tenth-legion"
APP="$BASE/app"
DATA="$BASE/data"
LOG="$BASE/install.log"
LABEL="ai.tenthlegion.bot"
AGENTS="$HOME/Library/LaunchAgents"
PY="${TENTHLEGION_PYTHON:-/Library/Developer/CommandLineTools/usr/bin/python3}"
# The PATH the background job runs with (tenthlegion/tenthlegionctl): a Claude Code anywhere else would not be found by it.
SERVICE_PATH="$HOME/.local/bin:/opt/homebrew/bin:/opt/homebrew/opt/node/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
B="" D="" R=""

say()  { printf '%s\n' "$*"; }
step() { printf '%s==>%s %s%s%s\n' "$D" "$R" "$B" "$*" "$R"; }
die()  { printf '\n%sStopped:%s %s\n' "$B" "$R" "$1" >&2; shift; for l in "$@"; do printf '  %s\n' "$l" >&2; done; exit 1; }

# quiet WHAT_FAILED COMMAND...: output goes to the log; on failure its last lines and the way on are shown.
quiet() {
  local what="$1"; shift
  printf '\n$ %s\n' "$*" >> "$LOG"
  "$@" >> "$LOG" 2>&1 < /dev/null && return 0
  printf '\n%s\n' "$(tail -n 12 "$LOG")" >&2
  die "$what" "Full log: $LOG" "Nothing is lost. Run the same line again to go on from here:" "$LINE"
}

ctl() { TENTHLEGION_HOME="$DATA" "$APP/tenthlegionctl" "$@"; }
head_of() { git -C "$APP" rev-parse "$1" 2>/dev/null || true; }
port() { "$PY" -c 'import json,sys; print((json.load(open(sys.argv[1])).get("web") or {}).get("port") or 8787)' "$DATA/config.local.json" 2>/dev/null || echo 8787; }
taken() { "$PY" -c 'import socket,sys; s=socket.socket(); s.settimeout(1); sys.exit(s.connect_ex(("127.0.0.1", int(sys.argv[1]))) != 0)' "$1"; }
answers() { curl -fs --noproxy '*' -o /dev/null --max-time 3 "http://127.0.0.1:$(port)/api/auth/state"; }
job_file() { launchctl print "gui/$(id -u)/$1" 2>/dev/null | sed -n 's/^[[:space:]]*path = //p' | head -1 || true; }

# Where the background job of this Mac runs from, "" when there is none.
installed_from() {
  local f; f="$(job_file "$LABEL")"
  [ -f "$f" ] || f="$AGENTS/$LABEL.plist"
  [ -f "$f" ] || return 0
  /usr/bin/plutil -extract WorkingDirectory raw -o - "$f" 2>/dev/null || true
}

check_mac() {
  [ "$(uname -s)" = Darwin ] || die "Tenth Legion runs on a Mac; this is $(uname -s)."
  [ "$(id -u)" != 0 ] || die "Please run this as yourself, without sudo." "It installs into your own home folder only."
  local v; v="$(sw_vers -productVersion)"
  [ "${v%%.*}" -ge 14 ] || die "Tenth Legion needs macOS 14 or later; this Mac has $v." "Update in System Settings > General > Software Update, then run the line again."
}

# Everything missing is listed at once, each with the command that installs it.
check_tools() {
  local missing=()
  # git and python3 in /usr/bin only open a dialog until the tools are there, so look before calling them.
  if ! xcode-select -p > /dev/null 2>&1 || ! [ -x "$PY" ] || ! "$PY" -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then
    missing+=("Apple's Command Line Tools (git and the Python that runs the service). Install them with:" "    xcode-select --install" "")
  fi
  CLAUDE="$(PATH="$SERVICE_PATH" command -v claude || true)"
  if [ -z "$CLAUDE" ]; then
    local other; other="$(command -v claude || true)"
    missing+=("Claude Code, which runs the commander and every agent.${other:+ The one at $other is out of reach of a background job.} Install it with:" "    curl -fsSL https://claude.ai/install.sh | bash" "then run \`claude\` once and sign in." "")
  fi
  [ ${#missing[@]} -eq 0 ] || die "this Mac still needs the following." "" "${missing[@]}" "Then run the same line again:" "    $LINE"
  # Setup works before signing in, so this is told at the end and stops nothing.
  SIGNED_IN=yes
  case "$("$CLAUDE" auth status 2>/dev/null < /dev/null || true)" in *'"loggedIn": false'*) SIGNED_IN=no ;; esac
}

check_other() {
  local from; from="$(installed_from)"
  case "$from" in
    ""|"$APP"/*) ;;
    *) die "Tenth Legion already runs on this Mac from another folder, and this would replace it:" "    ${from%/*}" "Update that one:    cd '${from%/*}' && git pull && ./tenthlegionctl deps && ./tenthlegionctl install" "Or remove it first: cd '${from%/*}' && ./tenthlegionctl uninstall" ;;
  esac
}

# The clone lands under its final name only when complete, so an interrupted one is simply made again.
get_code() {
  OLD="" NEW=""
  if [ ! -e "$APP" ]; then
    step "Downloading Tenth Legion to $APP"
    rm -rf "$BASE/app.part"
    quiet "the download from GitHub did not finish. Check the connection (or your proxy)." git clone -q --depth 1 "$REPO" "$BASE/app.part"
    mv "$BASE/app.part" "$APP"
    NEW="$(head_of HEAD)"
    return
  fi
  [ -d "$APP/.git" ] || die "$APP exists but is not a copy of Tenth Legion." "Move it away, then run the line again."
  step "Looking for an update"
  OLD="$(head_of HEAD)"
  quiet "GitHub could not be reached. Check the connection (or your proxy). What is installed was not changed." git -C "$APP" fetch -q origin main
  if ! git -C "$APP" merge --ff-only -q FETCH_HEAD >> "$LOG" 2>&1 < /dev/null; then
    git -C "$APP" status --short | head -10 >&2
    die "the program folder has changes of its own that the update would overwrite, so nothing was changed." \
        "Commit them there, then:  git -C '$APP' pull --rebase origin main" "and run the line again. Folder: $APP"
  fi
  NEW="$(head_of HEAD)"
}

# First install only: the starting settings, and a free port when another program has 8787.
first_settings() {
  [ ! -f "$DATA/config.local.json" ] || return 0
  mkdir -p "$DATA"
  quiet "the starting settings could not be written." env TENTHLEGION_HOME="$DATA" "$PY" "$APP/tenthlegion/core/onboard.py" init
  local p=8787
  taken "$p" || return 0
  while taken "$p"; do p=$((p + 1)); [ "$p" -lt 8887 ] || die "no free port between 8787 and 8886."; done
  say "    Port 8787 is in use by another program, so the page goes to $p."
  quiet "the port could not be written to the settings." env TENTHLEGION_HOME="$DATA" "$PY" "$APP/tenthlegion/core/onboard.py" set web.port "$p"
}

start() {
  step "Installing the Python packages (inside $APP)"
  quiet "the Python packages could not be installed. This needs the network (pypi.org)." ctl deps
  step "Starting the background service"
  quiet "the service did not start." ctl install
  local i
  for i in $(seq 1 60); do answers && break; sleep 1; done
  if ! answers; then
    tail -n 12 "$DATA/state/logs/tenthlegion.log" >&2 2>/dev/null || true
    die "the service started, but its page does not answer yet." "Run the line again; if it stays like this, open an issue with $DATA/state/logs/tenthlegion.log" \
        ${OLD:+"Back to the version before:  git -C '$APP' reset --keep $OLD && '$APP/tenthlegionctl' install"}
  fi
  printf '%s\n' "$NEW" > "$APP/.git/installed"
}

finish() {
  local url; url="http://localhost:$(port)"
  say ""
  if ! grep -q '"public_key"' "$DATA/state/web/auth.json" 2>/dev/null; then
    local out code
    out="$(ctl web-enroll < /dev/null 2>> "$LOG" || true)"
    code="$(printf '%s\n' "$out" | sed -n 's/.*code: \([^ ]*\).*/\1/p' | head -1)"
    say "${B}Tenth Legion is running.${R} Open the address, choose Register passkey and enter the code:"
    say ""
    say "    Address   ${B}$url${R}"
    say "    Code      ${B}${code:-$out}${R}   (valid 15 minutes)"
    say ""
    say "A new code:  $APP/tenthlegionctl web-enroll"
  else
    say "${B}Tenth Legion is running:${R} $url"
  fi
  if [ "$SIGNED_IN" = no ]; then
    say ""
    say "${B}One thing left:${R} Claude Code is installed but not signed in. Run \`claude\` in a terminal and sign in; the commander answers after that."
  fi
  say ""
  say "Your data:   $DATA"
  say "Update:      $LINE"
  say "Uninstall:   $LINE -s -- --uninstall"
}

install() {
  check_mac
  check_tools
  check_other
  mkdir -p "$BASE" && chmod 700 "$BASE"
  : > "$LOG"
  get_code
  if [ -n "$OLD" ] && [ "$(cat "$APP/.git/installed" 2>/dev/null)" = "$NEW" ] && [ -f "$DATA/config.local.json" ] && answers; then
    say "    Already the newest version (${NEW:0:7})."
  else
    [ -z "$OLD" ] || [ "$OLD" = "$NEW" ] || say "    ${OLD:0:7} -> ${NEW:0:7}"
    first_settings
    start
  fi
  finish
}

# Stops every background job that runs from this copy; jobs of another copy stay.
stop_jobs() {
  local f label i
  for f in "$AGENTS"/ai.tenthlegion.*.plist; do
    grep -qF "$APP/" "$f" 2>/dev/null || continue
    label="$(basename "$f" .plist)"
    if [ "$(job_file "$label")" = "$f" ]; then
      launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
      for i in $(seq 1 30); do [ -n "$(job_file "$label")" ] || break; sleep 0.5; done
      [ -z "$(job_file "$label")" ] || die "the background job $label does not stop." "Run the same line again."
    fi
    rm -f "$f"
    say "    stopped $label"
  done
}

confirmed() {
  [ "$YES" = no ] || return 0
  local word=""
  say "This deletes your settings, chats and memory in $DATA. It cannot be undone."
  { printf 'Type DELETE to go on: ' > /dev/tty && read -r word < /dev/tty; } 2>/dev/null || die "there is no terminal to confirm in." "Add --yes to delete without being asked."
  [ "$word" = DELETE ] || die "nothing was deleted."
}

uninstall() {
  [ "$(uname -s)" = Darwin ] || die "Tenth Legion runs on a Mac; this is $(uname -s)."
  [ -e "$APP" ] || [ -e "$DATA" ] || { say "Nothing to remove: $BASE is not there."; return 0; }
  [ "$DELETE" = no ] || [ ! -e "$DATA" ] || confirmed
  step "Stopping the background service"
  stop_jobs
  if [ "$DELETE" = yes ] && [ -e "$DATA" ]; then
    step "Deleting your data"
    # With paired phones the program itself unpairs them and clears the relay first; it names whatever stands in the way.
    if [ -f "$DATA/state/link/host_key.pem" ] && [ -x "$APP/tenthlegionctl" ]; then
      ctl erase-all --confirm DELETE < /dev/null || die "your data was not deleted, see above."
    fi
    rm -rf "$DATA"
  fi
  if [ -e "$APP" ]; then
    local changed=""
    [ ! -d "$APP/.git" ] || changed="$(git -C "$APP" status --porcelain 2>/dev/null | head -5; git -C "$APP" log --oneline 'refs/remotes/origin/main..HEAD' 2>/dev/null | head -5)"
    if [ -n "$changed" ]; then
      say "    The program folder has changes that are only there, so it stays: $APP"
      say "$changed" | sed 's/^/      /'
      say "    Delete it when you no longer need them:  rm -rf '$APP'"
    else
      step "Removing the program"
      rm -rf "$APP"
    fi
  fi
  rm -rf "$BASE/app.part" "$LOG"
  rmdir "$BASE" 2>/dev/null || true
  say ""
  if [ -e "$DATA" ]; then
    say "Tenth Legion is removed. Your settings, chats and memory stay in $DATA; installing again picks them up."
    say "To delete them too:  $LINE -s -- --uninstall --delete-data"
  else
    say "Tenth Legion is removed."
  fi
}

usage() {
  say "Install or update:     $LINE"
  say "Uninstall, keep data:  $LINE -s -- --uninstall"
  say "Uninstall everything:  $LINE -s -- --uninstall --delete-data [--yes]"
}

main() {
  local what=install a
  DELETE=no YES=no
  [ -t 1 ] && { B=$'\033[1m'; D=$'\033[36m'; R=$'\033[0m'; }
  for a in "$@"; do
    case "$a" in
      --uninstall) what=uninstall ;;
      --delete-data) DELETE=yes ;;
      --yes|-y) YES=yes ;;
      --help|-h) what=usage ;;
      *) usage >&2; die "unknown option: $a" ;;
    esac
  done
  [ "$DELETE" = no ] || [ "$what" != install ] || die "--delete-data goes with --uninstall."
  "$what"
}

{ main "$@"; exit; }
