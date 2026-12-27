#!/bin/bash
# usage: sweep.sh STATION ROUNDS ORDER PAUSE...
# Borrows a connected Wi-Fi card for a monitor interface, listens on every 2.4 GHz channel and gives it back.
# ORDER says what comes last: "monitor-last" removes the monitor interface after the link is up again, "link-last" before.
sta=$1 rounds=$2 order=$3 mon=testmon0
shift 3
phy=$(basename "$(readlink "/sys/class/net/$sta/phy80211")")
num=$(cat "/sys/class/net/$sta/phy80211/index")
p2p() { iw dev | awk -v p="phy#$num" '/^phy#/{on=($1==p)} on&&/wdev/{w=$2} on&&/type P2P-device/{print w; exit}'; }
say() { echo "$(date -u +%T.%3N) $*" | tee /dev/kmsg; }
try() { local said; said=$("$@" 2>&1) || say "FAILED: $1 $2 $3 $4: $said, link $(cat "/sys/class/net/$sta/operstate" "/sys/class/net/$sta/flags" | xargs)"; }

sweep() {
  local w t; w=$(p2p)
  say "take link=$(cat "/sys/class/net/$sta/operstate") p2p=${w:+yes}"
  try iw phy "$phy" interface add $mon type monitor
  try ip link set dev $mon alias "test owner=$$"
  try ip link set dev "$sta" down
  [ -n "$w" ] && try iw wdev "$w" p2p stop
  try ip link set dev $mon up
  tcpdump -Z root -p -n -i $mon -w /run/sweep.pcap 2>/dev/null & t=$!
  for f in 2412 2417 2422 2427 2432 2437 2442 2447 2452 2457 2462 2467 2472; do
    try iw dev $mon set freq $f; sleep 0.25
  done
  kill $t; wait $t 2>/dev/null
  say "give back heard=$(stat -c %s /run/sweep.pcap)"
  try ip link set dev $mon down
  [ -n "$w" ] && try iw wdev "$w" p2p start
  if [ "$order" = link-last ]; then
    try iw dev $mon del
    try ip link set dev "$sta" up
  else
    try ip link set dev "$sta" up
    try iw dev $mon del
  fi
}

for pause; do
  for n in $(seq "$rounds"); do
    say "pause $pause round $n"; sweep; sleep "$pause"
    nmcli -g GENERAL.STATE device show "$sta" >/dev/null; iw dev >/dev/null; ip -4 route show >/dev/null
  done
done
say finished
