# start.sh: sourced with NAME, the product, and TO, the version to offer. Puts back
# the 0.98.0 that an earlier step installed and set up, starts it, and has a
# directory offer TO.
# shellcheck shell=bash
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
attempt() { find /usr/local -maxdepth 3 -path "*/.$NAME-update-*/attempt.json" 2>/dev/null | head -1; }
installed() { "$D/$NAME" version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1; }
# until_replaced: wait until the new version is on and the update still under way.
until_replaced() {
  for _ in $(seq 1200); do
    [ -n "$(attempt)" ] && [ "$(installed)" = "$TO" ] && return
    sleep 0.1
  done
  fail "the update never got to $TO"
}
# data_dir: the product's data directory, which is $D or a folder in it.
data_dir() {
  local settings
  settings=$(find "$D" -name update.json -not -path "*/.$NAME-update-*" | head -1)
  [ -n "$settings" ] && dirname "$settings"
}
# cut_off: end the updater as a power failure does.
cut_off() {
  launchctl kill SIGKILL "system/$JOB"
  pkill -9 -f "^$D/$NAME update"
  launchctl bootout "system/$JOB" 2>/dev/null
  sleep 2
  [ -n "$(attempt)" ] || fail "the update ended before it was cut off"
}
# boot: run the job that settles a cut-off update, as launchd does at a start of
# the Mac. The package's scripts outlive the updater that cut_off ends, and
# rewrite the job's file. No boot finds them running, so they end first.
boot() {
  for _ in $(seq 120); do
    pgrep -fl '/(pre|post)install( |$)' || break
    sleep 1
  done
  launchctl bootout "system/$JOB-boot" 2>/dev/null
  launchctl bootstrap system "/Library/LaunchDaemons/$JOB-boot.plist" && return
  plutil -lint "/Library/LaunchDaemons/$JOB-boot.plist"
  fail "launchd does not take the job that settles an update"
}
up() { curl -sk --max-time 3 "https://127.0.0.1:$PORT/__version" | grep -qF "$1"; }

loaded() { launchctl print "system/com.$NAME" >/dev/null 2>&1 || launchctl print "system/$JOB" >/dev/null 2>&1; }
# state: what launchd and the updater are doing.
state() {
  date -u +%T
  for label in "com.$NAME" "$JOB" "$JOB-boot"; do
    echo "$label: $(launchctl print "system/$label" 2>&1 | grep -E 'state = |pid = |runs = |last exit|Could not' | tr -s '\t\n' ' ')"
  done
  pgrep -fl "^$D/$NAME"
  tail -3 "$LOG" 2>/dev/null | cut -c1-300
}

state
for label in "$JOB" "com.$NAME"; do launchctl bootout "system/$label" 2>/dev/null; done
# launchd forgets a job once its process has ended, and refuses to load it before.
for _ in $(seq 60); do
  loaded || break
  sleep 0.5
done
loaded && { state; tail -5 "$D"/logs/*.log | cut -c1-300; fail "launchd still has $NAME 30 seconds after it was told to stop it"; }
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
