#!/bin/bash
# later.sh <product>
#
# An update is cut off, and someone installs a later release over it by hand.
# That release has to stay, run, and end the update. Runs as root, after prove.sh.
set -u
NAME=$1 TO=0.99.0 LATER=0.99.2
HERE=${BASH_SOURCE%/*}
# shellcheck source-path=SCRIPTDIR
. "$HERE/start.sh"
until_replaced
cut_off

echo "== $LATER is installed over it"
installer -pkg "/tmp/pkgs/v$LATER/$NAME-$LATER-darwin-arm64.pkg" -target / || fail "$LATER does not install"
launchctl bootout "system/$JOB-boot" 2>/dev/null
launchctl bootstrap system "/Library/LaunchDaemons/$JOB-boot.plist"
for _ in $(seq 300); do [ -z "$(attempt)" ] && break; sleep 1; done
# The mark goes before the settle job is done.
for _ in $(seq 120); do pgrep -f "^$D/$NAME update" >/dev/null || break; sleep 1; done
pgrep -fl "^$D/$NAME update" && fail "the settle job does not end"
tail -5 "$LOG"
[ -z "$(attempt)" ] || { launchctl print "system/$JOB-boot"; fail "the update that was cut off was not ended"; }
for _ in $(seq 60); do up "$LATER" && break; sleep 1; done
[ "$(installed)" = "$LATER" ] || fail "$(installed) is installed, not $LATER"
up "$LATER" || fail "$LATER does not run"
echo "passed"
