#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Refuse to commit personal data or secrets: checks staged paths and every line the commit ADDS (existing
# lines are left alone). Your own identifiers go in
# dev/tools/secrets-local.txt, one extended regex per line, matched case-insensitively and git-ignored, so the list
# of what to hide is never itself committed (template: secrets-local.example.txt). Usage: dev/tools/secrets-check.sh
set -uo pipefail
ROOT="$(git rev-parse --show-toplevel)"; cd "$ROOT" || exit 1
LOCAL="dev/tools/secrets-local.txt"
ALLOW=""   # "path:substring" pairs that are known false positives, space separated (also honoured by tenthlegion/core/autopush.py)
PATTERNS=(
  '(^|[^0-9])1[3-9][0-9]{9}([^0-9]|$)'                                    # CN mobile number
  '\+[1-9][0-9 ]{8,15}[0-9]([^0-9]|$)'                                       # phone number in international form
  '[A-Za-z0-9._%+-]+@(gmail|outlook|hotmail|live|icloud|me|yahoo|qq|163|126|foxmail)\.'   # personal email
  '[A-Za-z0-9._%+-]+@([a-z0-9-]+\.)*(edu|ac)(\.[a-z]{2})?([^a-z]|$)'     # school email
  '[0-9]{8,10}:[A-Za-z0-9_-]{35}'                                          # Telegram bot token
  '[MN][A-Za-z0-9_-]{23,27}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,}'         # Discord bot token
  '(^|[^0-9])[0-9]{17,20}([^0-9]|$)'                                       # Discord user / channel / guild id
  'sk-ant-[A-Za-z0-9_-]{8}|ghp_[A-Za-z0-9]{20}|xox[bp]-|AKIA[0-9A-Z]{16}'  # Anthropic / GitHub / Slack / AWS keys
  '-----BEGIN [A-Z ]*PRIVATE KEY-----'                                     # private keys
  '/Users/[A-Za-z0-9_.-]+/'                                                # absolute home paths
)
LOCALS=()
[ -f "$LOCAL" ] && while IFS= read -r p; do [[ -z "$p" || "$p" == \#* ]] || LOCALS+=("$p"); done < "$LOCAL"
[ -f "$LOCAL" ] || echo "secrets-check: warning: $LOCAL missing, only generic patterns checked (copy secrets-local.example.txt)"

status=0
email="$(git config user.email || true)"
if [[ -z "$email" || "$email" == *.local || "$email" == *.lan ]]; then
  echo "secrets-check: warning: commit author email '${email:-<unset, git uses user@host>}' carries this Mac's host name;"
  echo "               consider: git config user.email <id>+<name>@users.noreply.github.com"
fi

while IFS= read -r f; do
  [ -z "$f" ] && continue
  case "$f" in
    *config.local.*|*projects.local.*|context/PREFERENCES.md|context/MAP.md|tests/private/*|tenthlegion/state/*|tenthlegion/bin/*|tenthlegion/vendor/*|*.session*|.env|"$LOCAL")
      echo "secrets-check: $f is private (local config / state / generated personal data) and must never be committed"; status=1; continue;;
    tenthlegion/web/static/icons/*|tenthlegion/web/static/brand/*) continue;;
    *.png|*.jpg|*.jpeg|*.heic|*.pdf|*.mov|*.mp4)
      echo "secrets-check: $f is an image/document; screenshots stay local (unstage it, or extend this rule deliberately)"; status=1; continue;;
    dev/tools/secrets-check.sh|dev/tools/secrets-local.example.txt) continue;;
  esac
  added="$(git diff --cached -U0 --no-color -- "$f" | grep -E '^\+' | grep -vE '^\+\+\+ ' | cut -c2- || true)"
  [ -z "$added" ] && continue
  check() {   # check FLAGS PATTERN
    local hits a
    hits="$(grep -n $1 -E -- "$2" <<<"$added" || true)"
    [ -z "$hits" ] && return
    for a in $ALLOW; do [ "${a%%:*}" = "$f" ] && hits="$(grep -vF -- "${a#*:}" <<<"$hits" || true)"; done
    [ -z "$hits" ] && return
    echo "secrets-check: $f adds a line matching /$2/:"; echo "$hits" | head -3 | cut -c1-140; status=1
  }
  for p in "${PATTERNS[@]}"; do check "" "$p"; done
  for p in ${LOCALS[@]+"${LOCALS[@]}"}; do check -i "$p"; done
done < <(git diff --cached --name-only --diff-filter=AM)
[ $status -eq 0 ] && echo "secrets-check: OK (${#PATTERNS[@]} generic + ${#LOCALS[@]} personal patterns on the added lines)"
exit $status
