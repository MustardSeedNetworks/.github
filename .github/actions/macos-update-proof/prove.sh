#!/bin/bash
# prove.sh <product> <offered> <expected> <outcome>
#
# Install 0.98.0, set up in an earlier step, and let the launchd update job, which
# is what Settings and the automatic mode use, install the offered version.
# Runs as root.
set -u
NAME=$1 TO=$2 WANT=$3 OUTCOME=$4
# shellcheck source-path=SCRIPTDIR
. "${BASH_SOURCE%/*}/start.sh"

sleep 5
for _ in $(seq 400); do
  launchctl print "system/$JOB" 2>/dev/null | grep -q 'state = running' || break
  sleep 1
done
sleep 10

echo "== log of the update job"
cut -c1-300 "$LOG"
echo "== recorded"
# In the data directory, which is $D itself or a folder in it. The copies an update
# makes hold one too.
STATUS=$(find "$D" -name update-status.json -not -path "*/.$NAME-update-*" | head -1)
[ -n "$STATUS" ] || fail "nothing is recorded"
cat "$STATUS"
echo
got=$("$D/$NAME" version | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1)
recorded=$(grep -oE '"outcome": *"[a-z_]+"' "$STATUS" | grep -oE '[a-z_]+"$' | tr -d '"')
echo "installed=$got recorded=${recorded:-nothing}"
[ "$got" = "$WANT" ] || fail "$got is installed, want $WANT"
up "$WANT" || fail "$WANT is not running"
[ "$recorded" = "$OUTCOME" ] || fail "recorded ${recorded:-nothing}, want $OUTCOME"
# The status names the offered version either way: as the target, or in the reason
# it was undone. The log cannot tell: it goes back with the data directory.
grep -qF "$TO" "$STATUS" || fail "the recorded update was not to $TO"
echo "passed"
