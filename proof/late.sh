#!/bin/bash
# An update that is ended during its download, by the units or jobs of a real product.
# usage: sudo late.sh PROGRAM NIAC-GO   Throwaway runner only.
set -euo pipefail
program=$1 niac=$2
os=$(uname)
if [[ $os == Darwin ]]; then place=/usr/local/widget; else place=/var/lib/widget; fi
own=$place/.widget-updating
like_widget() { sed -e 's#/var/lib/niac/\.niac#/var/lib/widget/data#g; s#/usr/local/niac/\.niac#/usr/local/widget/data#g' -e 's/niac/widget/g' "$1"; }
say() { echo "$(date -u +%H:%M:%S) $*"; }
fail() { echo "::error::$*"; ls -la "$own" "$place/data" || true; cat "$place/data/update-status.json" || true; exit 1; }
downloads() { if [[ -f $place/downloads ]]; then wc -l < "$place/downloads" | tr -d ' '; else echo 0; fi; }
waits() { [[ -f $place/data/update-request.json ]]; }
# within SECONDS N: succeeds once there were N downloads.
within() { local end=$((SECONDS + $1)); while ((SECONDS < end)); do [[ $(downloads) == "$2" ]] && return; sleep 1; done; return 1; }

if [[ $os == Darwin ]]; then
    install -d -o root -g wheel -m 755 $place $place/logs
    install -d -m 700 $place/data
    install -m 755 "$program" $place/widget
    for job in update update-boot; do like_widget "$niac/deploy/launchd/com.niac.$job.plist" > /Library/LaunchDaemons/com.widget.$job.plist; done
    cat > /Library/LaunchDaemons/com.widget.plist <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>Label</key><string>com.widget</string><key>ProgramArguments</key><array><string>$place/widget</string><string>serve</string></array><key>RunAtLoad</key><true/></dict></plist>
EOF
    chmod 644 /Library/LaunchDaemons/com.widget*.plist
    widget=$place/widget
    # Unloading ends a job that runs, as a shutdown does.
    down() { for job in com.widget.update com.widget.update-boot com.widget; do launchctl bootout system/$job 2>/dev/null || true; done; }
    up() { for job in com.widget com.widget.update com.widget.update-boot; do launchctl bootstrap system /Library/LaunchDaemons/$job.plist; done; }
    end_updater() { launchctl kill SIGKILL system/com.widget.update; }
else
    deb=$(mktemp -d)
    install -D -m 755 "$program" "$deb/usr/bin/widget"
    for unit in update.path update.service update-boot.service update-boot.timer; do
        install -d "$deb/usr/lib/systemd/system"
        like_widget "$niac/deploy/systemd/niac-$unit" > "$deb/usr/lib/systemd/system/widget-$unit"
    done
    printf '[Service]\nExecStart=/usr/bin/widget serve\n[Install]\nWantedBy=multi-user.target\n' > "$deb/usr/lib/systemd/system/widget.service"
    install -d "$deb/DEBIAN"
    printf 'Package: widget\nVersion: 1.0.0\nArchitecture: amd64\nMaintainer: proof\nDescription: proof\n' > "$deb/DEBIAN/control"
    dpkg-deb --build --root-owner-group "$deb" /tmp/widget.deb > /dev/null && dpkg -i /tmp/widget.deb > /dev/null
    install -d -m 755 $place
    install -d -m 700 $place/data
    systemctl daemon-reload
    widget=/usr/bin/widget
    down() { systemctl kill -s KILL widget-update.service 2>/dev/null || true; systemctl stop widget-update-boot.timer widget-update.path widget.service; systemctl reset-failed 'widget*' 2>/dev/null || true; }
    up() { systemctl start widget.service widget-update.path widget-update-boot.timer; }
    end_updater() { systemctl kill -s KILL widget-update.service; }
fi
# The updater tells one start of the computer from another by this record.
next_start() { down; rm -f "$own/settling.json"; up; say "the computer starts"; }
why() {
    if [[ $os == Darwin ]]; then
        cat $place/logs/* | tail -60
        # launchd names the reason for each start of a job.
        log show --last 40m --style compact --info --debug --predicate 'process == "launchd" AND eventMessage CONTAINS "com.widget"' | cut -c1-240 | tail -120
    else
        journalctl -u 'widget*' --no-pager | tail -60
    fi
}
trap '[[ $? == 0 ]] || why || true' EXIT

up
sleep 20
if [[ ${3:-} == trials ]]; then
    # Does anything start the updater a second time? Each case ten times. The times of every
    # start, end and download and of every change of the request go to one file.
    python3 - "$place" <<'EOF' &
import os, sys, time
place, last = sys.argv[1], None
path = place + "/data/update-request.json"
while True:
    try:
        st = os.stat(path); now = (st.st_ino, st.st_mtime_ns)
    except FileNotFoundError:
        now = None
    if now != last:
        with open(place + "/times", "a") as f:
            f.write("%.3f request %s\n" % (time.time(), "gone" if now is None else "written, inode %d" % now[0]))
        last = now
    time.sleep(0.002)
EOF
    watcher=$!
    count() { grep -c "updater .* $1" "$place/times" || true; }
    mark() { python3 -c 'import sys,time; print("%.3f script %s" % (time.time(), sys.argv[1]))' "$1" >> $place/times; }
    for case in killed killed-folder-changed killed-later-folder-changed ends-by-itself written-while-it-runs; do
        extra=0 again=0
        for trial in 1 2 3 4 5 6 7 8 9 10; do
            rm -f $place/data/update-request.json
            sleep 12
            echo "== $case $trial" >> $place/times
            if [[ $case == ends-by-itself ]]; then rm -f $place/hang; else touch $place/hang; fi
            sleep 12
            starts=$(count start) loads=$(count download)
            $widget ask
            for _ in $(seq 300); do [[ $(count download) != "$loads" ]] && break; sleep 0.1; done
            case $case in
            killed) mark kill; end_updater ;;
            killed-folder-changed) mark kill; end_updater; touch $place/other; rm $place/other; mark "folder changed" ;;
            killed-later-folder-changed) sleep 3; mark kill; end_updater; touch $place/other; rm $place/other; mark "folder changed" ;;
            written-while-it-runs) sleep 1; touch $place/data/update-request.json; sleep 1; mark kill; end_updater ;;
            esac
            sleep 25
            extra=$((extra + $(count start) - starts - 1)) again=$((again + $(count download) - loads - 1))
            pkill -KILL -f "widget update --scheduled" || true
        done
        say "$case: 10 times, $extra more starts and $again more downloads"
    done
    kill $watcher
    cat $place/times
    exit 0
fi
touch $place/hang
$widget ask
say "an administrator asks"
within 60 1 || fail "the request did not start the updater"
end_updater
sleep 2
waits || fail "the request is gone with the run that was ended"
say "ended during the download; the request waits"

for round in 1 2; do
    next_start
    began=$SECONDS
    within 120 $((round + 1)) && fail "start $round: the updater began within two minutes"
    [[ -f $own/asked-before.json ]] || fail "start $round: the first run did not note the request"
    within 360 $((round + 1)) || fail "start $round: the updater did not begin"
    say "start $round: the updater began by itself after $((SECONDS - began)) s"
    end_updater
    if [[ $round == 1 ]]; then
        within 400 3 && fail "a download that is ended each time is begun again and again"
        say "ended again; not begun once more in 400 s"
    fi
    waits || fail "start $round: the request is gone"
    [[ ! -e $own/tries.json ]] || fail "start $round: it was counted"
done

rm $place/hang
sleep 20 # a shutdown takes longer than launchd needs to tell of the last change
next_start
within 120 4 && fail "start 3: the updater began within two minutes"
within 360 4 || fail "the updater did not begin"
sleep 5
waits && fail "the request that was answered still waits"
grep -q '"outcome":"failed"' $place/data/update-status.json || fail "the status does not say what became of it"
say "a download that fails answers the request: $(cat $place/data/update-status.json)"

if [[ $os == Darwin ]]; then
    # What the uninstall scripts do before they remove the program: stop_update_jobs, then
    # settle, here twice and as if after a start.
    touch $place/hang
    for job in com.widget.update com.widget.update-boot; do launchctl bootout system/$job; done
    $widget ask
    rm -f "$own/settling.json"
    $widget update --settle
    sleep 170
    $widget update --settle
    sleep 30
    [[ $(downloads) == 4 ]] || fail "removing it began an update"
    pgrep -f "$place/widget update" && fail "an updater runs"
    say "with the jobs unloaded, --settle began no update"
fi
down
