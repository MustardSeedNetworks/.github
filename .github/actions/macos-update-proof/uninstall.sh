#!/bin/bash
# uninstall.sh <product>
#
# Does the product's own uninstaller leave an update alone that is running, and
# finish one that was cut off before it removes anything? Runs as root, after
# prove.sh, and leaves the product uninstalled.
set -u
NAME=$1 TO=0.99.0
HERE=${BASH_SOURCE%/*}

attempt() { find /usr/local -maxdepth 3 -path "*/.$NAME-update-*/attempt.json" 2>/dev/null | head -1; }
installed() { "$D/$NAME" version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1; }
runs() { launchctl print "system/com.$NAME" | awk '$1 == "runs" { print $3 }'; }
# uninstall <wanted status>: 0 for removed, 1 for refused.
uninstall() {
  "$D/uninstall.sh" >/tmp/uninstall.log 2>&1
  local status=$?
  cut -c1-300 /tmp/uninstall.log
  [ "$status" = "$1" ] || fail "the uninstaller ended with $status, want $1"
  [ "$1" = 0 ] && return
  [ -x "$D/$NAME" ] && [ -f "/Library/LaunchDaemons/com.$NAME.plist" ] &&
    [ -f "/Library/LaunchDaemons/$JOB-boot.plist" ] || fail "the refused uninstall removed something"
}
# until_replaced: wait until the new version is on and the update still under way.
until_replaced() {
  for _ in $(seq 1200); do
    [ -n "$(attempt)" ] && [ "$(installed)" = "$TO" ] && return
    sleep 0.1
  done
  fail "the update never got to $TO"
}

echo "== while an update runs"
# shellcheck source-path=SCRIPTDIR
. "$HERE/start.sh"
until_replaced
uninstall 1
for _ in $(seq 180); do [ -z "$(attempt)" ] && break; sleep 1; done
{ [ -z "$(attempt)" ] && up "$TO"; } || fail "the update did not finish after the refusal"

echo "== after an update was cut off with its data half replaced"
# shellcheck source-path=SCRIPTDIR
. "$HERE/start.sh"
until_replaced
launchctl kill SIGKILL "system/$JOB"
pkill -9 -f "^$D/$NAME update"
launchctl bootout "system/$JOB" 2>/dev/null
sleep 2
ATTEMPT=$(attempt)
[ -n "$ATTEMPT" ] || fail "the update was not cut off"
WORK=${ATTEMPT%/*}
DATA=$(dirname "$(find "$D" -name update-status.json -not -path "*/.$NAME-update-*" | head -1)")
# macOS swaps the data directory in one step, so no kill can be timed to leave it
# half replaced. This is the mark roots puts there while it is.
(umask 077 && echo '{}' >"$DATA/update-mixed.json")
launchctl kill SIGTERM "system/com.$NAME"
sleep 15
launchctl kickstart "system/com.$NAME"
sleep 5
before=$(runs)
sleep 45
echo "starts: ${before:-unknown}, 45 seconds later $(runs)"
[ -n "$before" ] && [ "$(runs)" = "$before" ] || fail "the refused start is repeated"
pgrep -f "^$D/$NAME( |$)" >/dev/null && fail "$NAME runs on half-replaced data"

echo "== the release to go back to is missing: nothing is removed"
mv "$WORK/$FROM" /tmp/kept || fail "the update kept no $FROM"
uninstall 1
[ -f "$DATA/update-mixed.json" ] || fail "the refused uninstall changed the data"

echo "== the release is there: the update is undone, then everything goes"
# The refused uninstall loaded the job that finishes an update at boot, which
# tries once right away.
for _ in $(seq 120); do pgrep -f "(^|/)$NAME update( |$)" >/dev/null || break; sleep 1; done
mv /tmp/kept "$WORK/$FROM"
uninstall 0
[ ! -e "$DATA/update-mixed.json" ] && [ -z "$(attempt)" ] || fail "the update was not finished"
grep -q rolled_back "$DATA/update-status.json" || fail "the data is not the one from before the update"
[ ! -e "$D/$NAME" ] && [ ! -e "/Library/LaunchDaemons/com.$NAME.plist" ] || fail "$NAME is still installed"

echo "== the kept data serves a new install"
installer -pkg "/tmp/pkgs/v$FROM/$NAME-$FROM-darwin-arm64.pkg" -target / >/dev/null || fail "it does not install"
for _ in $(seq 60); do up "$FROM" && break; sleep 1; done
up "$FROM" || { tail -5 "$D"/logs/*error.log; fail "$FROM does not start on the kept data"; }

echo "== --purge"
"$D/uninstall.sh" --purge >/tmp/uninstall.log 2>&1 || { cat /tmp/uninstall.log; fail "--purge failed"; }
[ ! -e "$D" ] || fail "--purge left $D"
echo "passed"
