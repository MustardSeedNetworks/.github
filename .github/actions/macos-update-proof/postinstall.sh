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

# Kills everything of the installation while the file, or a new one beside it, is
# being written: only the large one has more than a megabyte.
python3 - "$PLIST" <<'P' || fail "the update never wrote the settle job's file"
import os, subprocess, sys, time
path = sys.argv[1]

def seen(name):
    try:
        found = os.stat(name)
        return found.st_ino, found.st_size
    except FileNotFoundError:
        return None

def large():
    """The files beside it that are being written."""
    found = {entry.path: seen(entry.path) for entry in os.scandir(os.path.dirname(path)) if entry.path != path}
    return {name: file for name, file in found.items() if file and file[1] > 1_000_000}

for name in large():
    os.unlink(name)
before, end = seen(path), time.monotonic() + 180
while (now := seen(path)) == before and not (beside := large()):
    if time.monotonic() > end:
        sys.exit(1)
# The installer's services can start the package's script after this, so until none is left.
everything = "(^|/)(cp|install) |/(pre|post)install( |$)|/usr/sbin/installer|/(installd|package_script_service)( |$)"
quiet = 0
while quiet < 5 and time.monotonic() < end:
    quiet = quiet + 1 if subprocess.run(["pkill", "-9", "-f", everything]).returncode else 0
    time.sleep(0.1 if quiet else 0)
print("being written, inode and bytes:", now if now != before else beside, "then cut off with:", seen(path), large(), "before:", before)
for name in large():
    os.unlink(name)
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
