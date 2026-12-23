#!/bin/bash
# settle.sh <product>
#
# An update is cut off, settles as it does after a boot, and is then rolled back
# on request. Runs as root, after prove.sh.
set -u
NAME=$1 TO=0.99.0
HERE=${BASH_SOURCE%/*}
# shellcheck source-path=SCRIPTDIR
. "$HERE/start.sh"
until_replaced
cut_off

# ended: wait until no updater runs.
ended() {
  for _ in $(seq 300); do
    sleep 1
    pgrep -f "^$D/$NAME update" >/dev/null || return 0
  done
  fail "the updater does not end"
}
# ask <action> [version]: what the button in Settings does. A rollback names the
# version it goes back to; roots 0.77 refuses one that does not.
ask() {
  (umask 077 && printf '{"action":"%s","trigger":"request","requestedAt":"%s","by":"admin"%s}' \
    "$1" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${2:+,\"version\":\"$2\"}" >"$DATA/update-request.json")
  launchctl kickstart "system/$JOB"
  ended
  tail -3 "$LOG" | cut -c1-300
}
# reverted: did the last update end as one that was rolled back on request?
reverted() {
  cat "$DATA/update-status.json"
  grep -qE '"outcome": *"reverted"' "$DATA/update-status.json" || fail "the rollback is not recorded"
}
# unload: take the service out of launchd, as an installer that was cut off leaves it.
unload() {
  launchctl bootout "system/com.$NAME"
  for _ in $(seq 60); do
    launchctl print "system/com.$NAME" >/dev/null 2>&1 || return 0
    sleep 0.5
  done
  fail "the service does not stop"
}
DATA=$(data_dir) || fail "no update settings under $D"

echo "== it settles, as after a boot"
boot
# launchd may hold back a job that ran moments ago, so wait for the result.
for _ in $(seq 300); do [ -z "$(attempt)" ] && break; sleep 1; done
[ -z "$(attempt)" ] || { launchctl print "system/$JOB-boot"; tail -5 "$LOG"; fail "the update that was cut off was not settled"; }
ended
for _ in $(seq 60); do { up "$FROM" || up "$TO"; } && break; sleep 1; done
launchctl bootstrap system "/Library/LaunchDaemons/$JOB.plist"
if up "$FROM"; then
  echo "it settled on $FROM; updating again"
  ask install
fi
for _ in $(seq 60); do up "$TO" && break; sleep 1; done
up "$TO" || fail "$TO does not run after the update settled"

echo "== it is rolled back"
ask rollback "$FROM"
for _ in $(seq 60); do up "$FROM" && break; sleep 1; done
up "$FROM" || fail "$FROM does not run after the rollback"
reverted

echo "== it is rolled back while launchd does not know the service"
ask install
for _ in $(seq 60); do up "$TO" && break; sleep 1; done
up "$TO" || fail "$TO does not run after a second install"
unload
ask rollback "$FROM"
for _ in $(seq 60); do up "$FROM" && break; sleep 1; done
up "$FROM" || fail "$FROM does not run after a rollback that found no service"
reverted
echo "passed"
