#!/bin/bash
# uninstall.sh <product>
#
# Does the product's own uninstaller leave an update alone that is running, and
# finish one that was cut off before it removes anything? Runs as root, after
# prove.sh, and leaves the product uninstalled.
set -u
NAME=$1 TO=0.99.0
HERE=${BASH_SOURCE%/*}

# macOS asks for a password when the last trusted certificate goes, and nobody can
# answer here. With another one there, a removal goes through as it does once
# somebody has given the password; certificate.sh has the case without an answer.
{ openssl req -x509 -newkey rsa:2048 -nodes -days 2 -keyout /dev/null -out /tmp/another.pem -subj "/CN=another" 2>/dev/null &&
  perl -e 'alarm shift; exec @ARGV or exit 127' 120 security add-trusted-cert -d -r trustRoot \
    -k /Library/Keychains/System.keychain /tmp/another.pem; } ||
  { echo "::error::cannot trust another certificate"; exit 1; }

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
cut_off
ATTEMPT=$(attempt)
[ -n "$ATTEMPT" ] || fail "the update was not cut off"
WORK=${ATTEMPT%/*}
DATA=$(data_dir) || fail "no update settings under $D"
# macOS swaps the data directory in one step, so no kill can be timed to leave it
# half replaced. This is the mark roots puts there while it is.
(umask 077 && echo '{}' >"$DATA/update-mixed.json")
launchctl kill SIGTERM "system/com.$NAME"
sleep 15
launchctl kickstart "system/com.$NAME"
sleep 5
before=$(runs)
# launchd repeats a start that failed after this many seconds; 10 if the file has none.
interval=$(plutil -extract ThrottleInterval raw "/Library/LaunchDaemons/com.$NAME.plist") || interval=10
[ "$interval" -le 60 ] || fail "launchd waits $interval seconds between two starts: too long to see a repeated one here"
sleep $((3 * interval + 5))
echo "starts: ${before:-unknown}, $((3 * interval + 5)) seconds later $(runs)"
[ -n "$before" ] && [ "$(runs)" = "$before" ] || fail "the refused start is repeated"
pgrep -f "^$D/$NAME( |$)" >/dev/null && fail "$NAME runs on half-replaced data"

echo "== the release to go back to is missing: nothing is removed"
mv "$WORK/$FROM" /tmp/kept || fail "the update kept no $FROM"
uninstall 1
[ -f "$DATA/update-mixed.json" ] || fail "the refused uninstall changed the data"

echo "== the release is there: the update is undone, then everything goes"
# The refused uninstall loaded the job that finishes an update at boot, which
# tries once: right away, or up to 10 seconds later if it ran just before, because
# launchd spaces the starts of a job. So it is over once none has run for 15 seconds.
calm=0
for _ in $(seq 180); do
  if pgrep -f "(^|/)$NAME update( |$)" >/dev/null; then calm=0; else calm=$((calm + 1)); fi
  [ "$calm" -lt 15 ] || break
  sleep 1
done
[ "$calm" -ge 15 ] || fail "an update still runs after the refusal"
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
