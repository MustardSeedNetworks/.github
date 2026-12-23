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
# As the first release's package left it: an earlier case may have put another there.
install -m 644 -o root -g wheel /tmp/boot.plist "$PLIST"
# shellcheck source-path=SCRIPTDIR
. "$HERE/start.sh"

# Kills everything of the installation once the file, or a new one beside it, is
# being written.
python3 - "$PLIST" <<'P' || fail "the update never wrote the settle job's file"
import os, subprocess, sys, time
path = sys.argv[1]

def seen(name):
    try:
        found = os.stat(name)
        return found.st_ino, found.st_size
    except FileNotFoundError:
        return None

before, end = seen(path), time.monotonic() + 180
while seen(path) == before and seen(path + ".new") is None:
    if time.monotonic() > end:
        sys.exit(1)
subprocess.run(["pkill", "-9", "-f", "/(pre|post)install( |$)"])
subprocess.run(["pkill", "-9", "-x", "cp|install|sync|mv|installer|installd|package_script_service"])
print("cut off with", {name: seen(name) for name in (path, path + ".new")}, "before:", before)
P
cut_off
pgrep -fl '/(pre|post)install( |$)' && fail "the package's script is still running"

echo "== the boot finds a whole file"
cmp -s "$PLIST" /tmp/boot.plist || cmp -s "$PLIST" /tmp/large-boot.plist ||
  fail "the file of the settle job is $(stat -f '%z bytes' "$PLIST" 2>/dev/null || echo missing), neither the old one nor the new one"

echo "== and settles the update"
[ -n "$(attempt)" ] || fail "no update is under way"
launchctl bootstrap system "/Library/LaunchDaemons/com.$NAME.plist" 2>/dev/null
boot
for _ in $(seq 300); do [ -z "$(attempt)" ] && break; sleep 1; done
[ -z "$(attempt)" ] || { launchctl print "system/$JOB-boot"; tail -5 "$LOG"; fail "the update that was cut off was not settled"; }
for _ in $(seq 120); do pgrep -f "^$D/$NAME update" >/dev/null || break; sleep 1; done
for _ in $(seq 60); do { up "$FROM" || up "$TO"; } && break; sleep 1; done
{ up "$FROM" || up "$TO"; } || fail "nothing runs after the update settled"
echo "it settled on $(installed)"
install -m 644 -o root -g wheel /tmp/boot.plist "$PLIST"
echo "passed"
