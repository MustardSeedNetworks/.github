#!/bin/bash
# postinstall.sh <product>
#
# The power goes while the package of an update writes the launchd file of the job
# that settles such an update. The next boot needs that file whole, the old one or
# the new one, and has to settle the update. Runs as root, after prove.sh.
set -u
NAME=$1 TO=0.99.3
HERE=${BASH_SOURCE%/*}
PLIST=/Library/LaunchDaemons/com.$NAME.update-boot.plist
# NIAC's package holds the file; the scripts of Seed's and Stem's write it.
WRITER=script
[ "$NAME" = niac ] && WRITER=package
restore() {
  install -m 644 -o root -g wheel /tmp/boot.plist "$PLIST"
  # What the cut left half written, listed by cut-postinstall.py.
  while read -r file; do rm -f "$file"; done </tmp/partial-files
}
: >/tmp/partial-files
# As the first release's package left it: an earlier case may have put another there.
restore
trap restore EXIT
# shellcheck source-path=SCRIPTDIR
. "$HERE/start.sh"

if [ "$WRITER" = package ]; then
  echo "== Apple's installer is cut off while it unpacks the settle job's file"
else
  echo "== the package's script is cut off while it writes the settle job's file"
fi
python3 -I "$HERE/cut-postinstall.py" cut "$WRITER" "$PLIST" /tmp/large-boot.plist || fail "the package was not cut off while it wrote the settle job's file"
cut_off

echo "== the boot finds a whole file"
cmp -s "$PLIST" /tmp/boot.plist || cmp -s "$PLIST" /tmp/large-boot.plist ||
  fail "the file of the settle job is $(stat -f '%z bytes' "$PLIST" 2>/dev/null || echo missing), neither the old one nor the new one"

echo "== and settles the update"
launchctl bootstrap system "/Library/LaunchDaemons/com.$NAME.plist" 2>/dev/null
boot
for _ in $(seq 300); do [ -z "$(attempt)" ] && break; sleep 1; done
[ -z "$(attempt)" ] || { launchctl print "system/$JOB-boot"; tail -5 "$LOG"; fail "the update that was cut off was not settled"; }
for _ in $(seq 120); do pgrep -f "^$D/$NAME update" >/dev/null || break; sleep 1; done
for _ in $(seq 60); do { up "$FROM" || up "$TO"; } && break; sleep 1; done
{ up "$FROM" || up "$TO"; } || fail "nothing runs after the update settled"
echo "it settled on $(installed)"

echo "== the package, run again, finishes and puts the new file there in one step"
restore
python3 -I "$HERE/cut-postinstall.py" watch "$WRITER" "$PLIST" /tmp/large-boot.plist "/tmp/pkgs/v$TO/$NAME-$TO-darwin-arm64.pkg" ||
  fail "the package did not install, or the settle job's file was not whole all the time"
echo "passed"
