#!/bin/bash
# prove.sh <product> <offered> <expected> <outcome>
#
# Install 0.98.0, set up in an earlier step, and let the launchd update job, which
# is what Settings and the automatic mode use, install the offered version.
# Runs as root.
set -u
NAME=$1 TO=$2 WANT=$3 OUTCOME=$4
case "$NAME" in
  seed) PORT=8443 ;;
  stem) PORT=8444 ;;
  niac) PORT=8445 ;;
  *)
    echo "no such product: $NAME"
    exit 1
    ;;
esac
FROM=0.98.0
D=/usr/local/$NAME JOB=com.$NAME.update
LOG=$D/logs/update.log

fail() { echo "::error::$NAME, $FROM to $TO: $*"; exit 1; }
up() { curl -sk --max-time 3 "https://127.0.0.1:$PORT/__version" | grep -q "$1"; }

for label in "$JOB" "com.$NAME"; do launchctl bootout "system/$label" 2>/dev/null; done
for _ in $(seq 40); do pgrep -f "^$D/$NAME " >/dev/null || break; sleep 0.5; done
rm -rf "$D" "/usr/local/.$NAME"-*
cp -pR "/tmp/snap" "$D"
rm -f "$LOG"
find "$D" -name update-status.json -delete
launchctl bootstrap system "/Library/LaunchDaemons/com.$NAME.plist"
launchctl bootstrap system "/Library/LaunchDaemons/$JOB.plist"
for _ in $(seq 60); do up "$FROM" && break; sleep 1; done
up "$FROM" || { tail -5 "$D"/logs/*error.log; fail "$FROM did not start"; }

# A directory offers the newest release in it, so it holds only this one, and the
# running one, which the updater wants at hand to put it back.
rm -rf /tmp/mirror
mkdir /tmp/mirror
cp -R "/tmp/pkgs/v$TO" "/tmp/pkgs/v$FROM" /tmp/mirror/
echo "v$TO" >/tmp/mirror/latest

"$D/$NAME" update --mode automatic --source /tmp/mirror || fail "the update settings were refused"
launchctl kickstart "system/$JOB"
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
grep -q "$TO" "$STATUS" || fail "the recorded update was not to $TO"
echo "passed"
