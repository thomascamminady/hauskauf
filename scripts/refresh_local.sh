#!/bin/bash
# Daily Kleinanzeigen refresh for a Mac (the portal refuses GitHub's servers): scrape, rebuild, check, publish.
#
#   scripts/refresh_local.sh            run once
#   scripts/refresh_local.sh install    run once a day, as soon as the Mac is properly awake after 07:00
#   scripts/refresh_local.sh uninstall  stop the daily run
#
# Keeps the Mac awake while it runs (caffeinate): falling asleep mid-crawl drops connections.
# Works in its own clone, so it never touches your working copy. Nothing is published if the scrape is
# incomplete, a check fails or the feed contains something that looks like an address or a name.
set -euo pipefail
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export GIT_SSH_COMMAND="ssh -o BatchMode=yes -o ConnectTimeout=20"

LABEL="local.hauskauf-refresh"
BASE="$HOME/Library/Application Support/hauskauf-refresh"
CLONE="$BASE/repo"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/Library/Logs/hauskauf-refresh.log"
REMOTE="git@github.com:thomascamminady/hauskauf.git"

case "${1:-run}" in
install)
  mkdir -p "$BASE" "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
  [ -d "$CLONE/.git" ] || git clone -q "$REMOTE" "$CLONE"
  cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>/usr/bin/caffeinate</string><string>-is</string><string>/bin/bash</string><string>$CLONE/scripts/refresh_local.sh</string><string>daily</string></array>
  <key>StartInterval</key><integer>1800</integer>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
  <key>ProcessType</key><string>Background</string>
</dict></plist>
PLIST
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$PLIST"
  echo "installed: once a day after 07:00, log in $LOG"
  exit ;;
uninstall)
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  rm -f "$PLIST"
  echo "daily run removed (the clone in $BASE can be deleted)"
  exit ;;
daily) # called every 30 minutes; goes on only if today's run is still due
  [ "$(date +%H)" -ge 7 ] || exit 0
  [ "$(cat "$BASE/last-success" 2>/dev/null)" != "$(date +%F)" ] || exit 0
  # Asleep with the lid closed, macOS wakes for seconds at a time (no "Graphics"): a crawl would be cut off.
  pmset -g systemstate | grep -q Graphics || exit 0
  tries="$(grep -c "^$(date +%F)$" "$BASE/attempts" 2>/dev/null || true)"
  [ "${tries:-0}" -lt 3 ] || exit 0
  date +%F >> "$BASE/attempts" ;;
run) ;;
*) echo "usage: $0 [install|uninstall]" >&2; exit 2 ;;
esac

refresh() {
  cd "$CLONE"
  git fetch -q origin main
  git checkout -q main
  git reset -q --hard origin/main
  local out
  out="$(uv run scripts/scrape.py --sources=kleinanzeigen 2>&1)"
  echo "$out"
  if grep -q "::warning::\|INCOMPLETE" <<<"$out"; then echo "scrape incomplete – not publishing"; return 2; fi
  uv run scripts/build.py
  uv run pytest -q
  if grep -qiE "straße [0-9]|str\. [0-9]|herr |frau " data/feed.json; then echo "possible personal data – not publishing"; return 2; fi
  git add data/feed.json data/tracking.json data/listings.csv overview.html offers.html index.html
  git -c user.name=thomascamminady -c user.email=24543638+thomascamminady@users.noreply.github.com \
    commit -qm "Refresh data $(date +%F) (Kleinanzeigen)"
  git push -q origin main
}

# Not "(refresh) || rc=$?": bash would then ignore errors inside refresh and publish after a failed check.
attempt() {
  set +e
  (set -e; refresh)
  rc=$?
  set -e
}

# The whole script is read before it runs (main is a function), so updating the clone mid-run is safe.
main() {
  echo "=== $(date '+%F %T') start"
  # After waking up the network can take a moment.
  for _ in 1 2 3 4 5 6; do curl -fsS -m 10 -o /dev/null https://github.com && break; sleep 20; done
  local rc
  attempt
  if [ "$rc" -eq 1 ] || [ "$rc" -gt 2 ]; then # e.g. GitHub's own refresh pushed meanwhile: start over once
    echo "attempt failed ($rc) – trying once more"; sleep 60; attempt
  fi
  echo "=== $(date '+%F %T') $([ "$rc" -eq 0 ] && echo published || echo "failed ($rc)")"
  if [ "$rc" -eq 0 ]; then date +%F > "$BASE/last-success"; rm -f "$BASE/attempts"; fi
  exit "$rc"
}
main
