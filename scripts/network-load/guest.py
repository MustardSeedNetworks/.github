"""Runs inside the virtual machine, as root: makes a small network and works on it."""

from __future__ import annotations

import http.cookiejar
import json
import os
import random
import re
import secrets
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

API = "https://localhost:8443/api/v1"
WORK = Path("/var/tmp/load")
COUNTS: dict[str, int] = {}
NOTES: list[str] = []
LOCK = threading.Lock()


def count(what: str, note: str = "") -> None:
    with LOCK:
        COUNTS[what] = COUNTS.get(what, 0) + 1
        if note and len(NOTES) < 40 and note not in NOTES:
            NOTES.append(f"{what}: {note}")


def do(command: str, timeout: float = 60) -> tuple[bool, str]:
    """Never waits for a program that cannot be ended."""
    process = subprocess.Popen(["/bin/sh", "-c", command], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
    try:
        said = process.communicate(timeout=timeout)[0]
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, 9)
        return False, "no answer in time"
    return process.returncode == 0, said.strip()[-600:]


def must(command: str, timeout: float = 300) -> str:
    ok, said = do(command, timeout)
    if not ok:
        raise SystemExit(f"{command[:200]}: {said}")
    return said


def going(end: float) -> bool:
    """A load beside the sweeps ends with them."""
    return time.time() < end and not any(WORK.glob("sweep*.json"))


# --- the network ---------------------------------------------------------------------

def lab() -> None:
    must("modprobe mac80211_hwsim radios=2")
    time.sleep(3)
    phys = sorted(p.name for p in Path("/sys/class/ieee80211").iterdir())
    names = [must(f"ls /sys/class/ieee80211/{p}/device/net").split()[0] for p in phys[-2:]]
    print(phys, names)
    must("ip netns add ap; ip netns add peer")
    must(f"iw phy {phys[-2]} set netns name ap")
    Path("/run/ap.conf").write_text(f"interface={names[0]}\ndriver=nl80211\nssid=load\nhw_mode=g\nchannel=6\nwpa=2\nwpa_key_mgmt=WPA-PSK\n"
                                    "rsn_pairwise=CCMP\nwpa_passphrase=only-in-this-vm\n")
    must(f"ip -n ap link set lo up; ip -n ap link set {names[0]} up; ip -n ap addr add 10.88.0.1/24 dev {names[0]}")
    must("ip netns exec ap hostapd -B -P /run/ap.pid /run/ap.conf >/run/ap.log 2>&1")
    must(f"ip netns exec ap dnsmasq --conf-file=/dev/null --interface={names[0]} --bind-interfaces --dhcp-range=10.88.0.10,10.88.0.50,1h "
         "--pid-file=/run/ap-dns.pid --dhcp-leasefile=/run/ap.leases --port=0 >/run/ap-dns.log 2>&1")
    must("ip link add lab0 type veth peer name lab1; ip link set lab1 netns peer; ip addr add 10.77.0.1/24 dev lab0; ip link set lab0 up")
    must("ip -n peer link set lo up; ip -n peer link set lab1 up; for n in $(seq 2 30); do ip -n peer addr add 10.77.0.$n/24 dev lab1; done")
    for _ in range(12):
        ok, said = do(f"nmcli device wifi rescan ifname {names[1]}; sleep 3; nmcli device wifi connect load password only-in-this-vm ifname {names[1]}", 60)
        if ok:
            break
        time.sleep(3)
    else:
        raise SystemExit(f"the client does not join: {said}")
    (WORK / "client").write_text(names[1])
    # Joining again looks at one channel, so it takes seconds, as on a real card that knows its network.
    must(f"nmcli connection modify load 802-11-wireless.band bg 802-11-wireless.channel 6; nmcli connection up load ifname {names[1]}")
    print("devices as the supplicant made them:", must("iw dev; cat /sys/module/mac80211_hwsim/parameters/support_p2p_device"))
    print(must(f"iw phy {phys[-1]} info | grep -A14 -E 'interface modes|interface combinations'"))
    if "P2P-device" not in must("iw dev"):
        print("P2P device by hand:", do(f"iw phy {phys[-1]} interface add p2p0 type __p2pdev && iw wdev $(iw dev | awk '/wdev/{{w=$2}} /type P2P-device/{{print w}}') p2p start"))
    start = time.monotonic()
    must(f"ip link set {names[1]} down; sleep 1; ip link set {names[1]} up; until [ $(cat /sys/class/net/{names[1]}/operstate) = up ]; do sleep 0.1; done", 60)
    print(f"joined again after {time.monotonic() - start - 1:.1f} s")
    print(must("uname -r; ip -br link; iw dev; nmcli -t device"))


# --- the loads -----------------------------------------------------------------------

class Seed:
    def __init__(self, password: str) -> None:
        self.password = password
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl._create_unverified_context()),
                                                  urllib.request.HTTPCookieProcessor(self.jar))
        self.csrf = ""

    def call(self, method: str, path: str, body: object = None, step_up: str = "", timeout: float = 90) -> tuple[int, dict]:
        headers = {"Content-Type": "application/json", "X-CSRF-Token": self.csrf}
        if step_up:
            headers["X-Seed-Step-Up"] = step_up
        request = urllib.request.Request(API + path, method=method, headers=headers, data=None if body is None else json.dumps(body).encode())
        try:
            with self.opener.open(request, timeout=timeout) as response:
                return response.status, json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as error:
            return error.code, {"error": error.read().decode(errors="replace")[:300]}
        except (OSError, ValueError) as error:
            return 0, {"error": str(error)}

    def sign_in(self) -> None:
        status, said = self.call("POST", "/auth/login", {"username": "admin", "password": self.password})
        if status != 200:
            raise SystemExit(f"sign-in: {status} {said.get('error')}")
        self.csrf = self.call("GET", "/auth/csrf")[1].get("token", "")

    def confirm(self) -> str:
        return self.call("POST", "/auth/step-up", {"password": self.password})[1].get("token", "")


def seed_ready(client: str) -> Seed:
    kept = WORK / "password"
    if not kept.exists():
        kept.touch(0o600)
        kept.write_text(secrets.token_urlsafe(24))
        must("systemctl stop seed; sudo -u seed env -C /var/lib/seed seed license trial")
        must(f"seed setup --password-stdin --updates off < {kept}")
        must(f"seed interface approve lab0; seed interface approve {client}; systemctl start seed; sleep 5")
    seed = Seed(kept.read_text())
    seed.sign_in()
    status, said = seed.call("PUT", "/interface", {"interface": "lab0"})
    count("choose the interface", f"{status} {said.get('error', '')}")
    return seed


def load_seed(end: float) -> None:
    client = (WORK / "client").read_text()
    seed = seed_ready(client)

    def discover() -> None:
        while going(end):
            status, said = seed.call("POST", "/discovery/engine/scan", {"scanType": "full", "includeWired": True, "includeWifi": True, "includeNameRes": True,
                                                                        "includePortScan": True, "includeProfiling": True, "freshWiredScan": True,
                                                                        "freshWifiScan": True, "portScanIntensity": "quick"})
            count(f"discovery {status}", str(said.get("error", "")))
            time.sleep(2 if status == 200 else 5)

    def watch() -> None:
        while going(end):
            for path in ("/telemetry/link", "/interfaces", "/wifi/wifi/scan", "/wifi/wifi/status"):
                status, said = seed.call("GET", path)
                count(f"GET {path} {status}", str(said.get("error", "")))
            time.sleep(1)

    def capture() -> None:
        while going(end):
            status, said = seed.call("POST", "/wifi/capture/start", {"card": client}, seed.confirm())
            count(f"capture start {status}", str(said.get("error", "")))
            time.sleep(random.uniform(8, 20))
            status, said = seed.call("GET", "/wifi/capture")
            count(f"capture is {said.get('state')}", str(said.get("problem", "")))
            if "seedmon0" in do("ip -br link", 5)[1]:
                count("monitor interface seen")
            status, said = seed.call("POST", "/wifi/capture/stop")
            count(f"capture stop {status}", str(said.get("error", "")))
            time.sleep(random.uniform(3, 10))

    together(discover, watch, capture)


def load_links(end: float) -> None:
    """The cable of the network that is scanned, and a VLAN on it."""
    while going(end):
        ok = do("ip -n peer link set lab1 down", 20)[0]
        time.sleep(random.uniform(0.2, 3))
        ok &= do("ip -n peer link set lab1 up", 20)[0]
        do("ip link add link lab0 name lab0.7 type vlan id 7 && ip link set lab0.7 up; sleep 0.3; ip link del lab0.7", 20)
        count("cable out and in" if ok else "cable FAILED")
        time.sleep(random.uniform(1, 6))


def load_namespaces(end: float) -> None:
    do("ip link add loadbr type bridge; ip link set loadbr up", 20)

    def one(n: int) -> None:
        turn = 0
        while going(end):
            turn += 1
            away = random.choice((f"ip netns del load{n}", f"ip link del va{n}; ip netns del load{n}"))
            ok, said = do(f"""ip netns add load{n} && ip link add va{n} type veth peer name vb{n} && ip link set vb{n} netns load{n} &&
ip link set va{n} master loadbr up && ip -n load{n} addr add 10.99.{n}.{turn % 250 + 1}/16 dev vb{n} && ip -n load{n} link set vb{n} up &&
ip -n load{n} route add default dev vb{n}; r=$?; {away}; exit $r""", 45)
            count("namespace made and deleted" if ok else "namespace FAILED", "" if ok else said)

    together(*[lambda n=n: one(n) for n in range(1, 5)])
    do("ip link del loadbr", 20)


def load_containers(end: float) -> None:
    def one(n: int) -> None:
        while going(end):
            ok, said = do(f"podman run -d --rm --name load{n} localhost/load-init >/dev/null && podman exec load{n} systemctl is-system-running --wait", 90)
            up = ok or "degraded" in said
            count("container with systemd came up" if up else "container FAILED", "" if up else said)
            do(f"podman rm -f -t 5 load{n}", 60)

    together(*[lambda n=n: one(n) for n in range(1, 4)])


def load_sweep(order: str, rounds: str, pauses: list[str]) -> None:
    client = (WORK / "client").read_text()
    log = WORK / "sweep.log"
    must(f"bash /var/tmp/sweep.sh {client} {rounds} {order} {' '.join(pauses)} > {log} 2>&1", 7500)
    said = log.read_text()
    for what in re.findall(r"take (link=\S+ p2p=\w*)", said):
        count(f"taken with {what}")
    for size in re.findall(r"heard=(\d+)", said):
        count("sweep heard frames" if int(size) > 24 else "sweep heard nothing")
    for what in re.findall(r"FAILED: (.*)", said):
        count(f"command failed: {what[:120]}")
    count("finished" if "finished" in said else "NOT FINISHED")


def together(*work) -> None:  # noqa: ANN002
    threads = [threading.Thread(target=w, daemon=True) for w in work]
    for t in threads:
        t.start()
    for t in threads:
        t.join(1500)


# --- does the link of a lent card come up again? --------------------------------------

def state(client: str) -> str:
    return must(f"nmcli -g GENERAL.STATE device show {client}").split()[0]


def reach(client: str, case: str) -> None:
    """Brings the card into the state the case starts from."""
    ap = "ip netns exec ap hostapd -B -P /run/ap.pid /run/ap.conf >/run/ap.log 2>&1"
    must(f"pgrep -x hostapd >/dev/null || {ap}")
    if not do("nmcli -g NAME connection | grep -qx load")[0]:
        must("nmcli connection add type wifi con-name load ssid load wifi-sec.key-mgmt wpa-psk wifi-sec.psk only-in-this-vm")
    must("nmcli connection modify load connection.autoconnect yes 802-11-wireless.band bg 802-11-wireless.channel 6")
    for _ in range(10):
        if do(f"nmcli -w 40 connection up load ifname {client}", 50)[0]:
            break
        time.sleep(3)
    if case == "out of reach":
        must("kill $(cat /run/ap.pid)")
    elif case == "no profile":
        must("nmcli connection delete load")
    elif case == "autoconnect off":
        must("nmcli connection modify load connection.autoconnect no; nmcli connection down load")
    want = "100" if case in ("connected", "joining") else "30"
    since, end = time.monotonic(), time.monotonic() + 150
    # The state has to last, so that nothing is still under way.
    while time.monotonic() - since < 12:
        if state(client) != want:
            since = time.monotonic()
        if time.monotonic() > end:
            raise SystemExit(f"{case}: the card is in state {state(client)}")
        time.sleep(0.5)


def stamp() -> str:
    now = time.time()
    return time.strftime("%H:%M:%S", time.gmtime(now)) + f".{int(now % 1 * 1000):03d}"


def question(seconds: float, cases: list[str]) -> None:
    client = (WORK / "client").read_text()
    phy = Path(f"/sys/class/net/{client}/phy80211").resolve().name
    trace = Path("/sys/kernel/tracing")
    for form in ("dev->name:string", "+0(dev->name):string", ""):
        what = f" name={form}" if form else ""
        if do(f"echo 'f:raised ieee80211_open{what}' > {trace}/dynamic_events && echo 'f:lowered ieee80211_stop{what}' >> {trace}/dynamic_events")[0]:
            break
    print("trace:", form or "without names", do(f"cat {trace}/dynamic_events; echo 1 > {trace}/events/fprobes/enable")[1])
    must("nmcli general logging level DEBUG domains DEVICE,PLATFORM,WIFI,SUPPLICANT,CORE")
    for case in cases:
        case = case.replace("_", " ")
        for turn in range(1, 4):
            try:
                lent(client, phy, trace, case, turn, seconds)
            except SystemExit as error:
                print(f"## {case} {turn}: DID NOT RUN: {error}", flush=True)
                do("ip link del testmon0; ip link set " + client + " up")


def lent(client: str, phy: str, trace: Path, case: str, turn: int, seconds: float) -> None:
    reach(client, case)
    p2p = do("iw dev | awk '/wdev/{w=$2} /type P2P-device/{print w}'")[1]

    def take() -> None:
        must(f"iw phy {phy} interface add testmon0 type monitor; ip link set dev testmon0 alias test")
        must(f"ip link set dev {client} down")
        if p2p:
            must(f"iw wdev {p2p} p2p stop")
        must("ip link set dev testmon0 up")

    def give_back() -> None:
        do("ip link set dev testmon0 down")
        if p2p:
            do(f"iw wdev {p2p} p2p start")
        do(f"ip link set dev {client} up; iw dev testmon0 del")

    if case == "joining":
        take()
        time.sleep(3.5)
        give_back()
        time.sleep(2)
    before = f"{state(client)} link {Path(f'/sys/class/net/{client}/operstate').read_text().strip()}"
    do(f"echo > {trace}/trace")
    monitor = subprocess.Popen(["ip", "-ts", "-o", "monitor", "link"], stdout=subprocess.PIPE, text=True)
    took, start = stamp(), time.time()
    take()
    busy, tunes, ups, flags = [], 0, [], ""
    while time.time() - start < seconds:
        for mhz in range(2412, 2473, 5):
            ok, said = do(f"iw dev testmon0 set freq {mhz}", 20)
            tunes += 1
            if not ok:
                busy.append((round(time.time() - start, 2), said[-60:]))
            now = Path(f"/sys/class/net/{client}/flags").read_text().strip()
            if now != flags:
                ups.append((round(time.time() - start, 2), now))
                flags = now
            time.sleep(0.25)
    lent_state = state(client)
    monitor.terminate()
    changes = [line[:150] for line in monitor.communicate()[0].split("\n") if f"{client}:" in line]
    give_back()
    opened = do(f"grep -E 'raised|lowered' {trace}/trace")[1]
    kept = f"journalctl --no-pager -o short-precise -u NetworkManager -u wpa_supplicant --since '{took.split('.')[0]}'"
    (WORK / f"question-{case.replace(' ', '-')}-{turn}.txt").write_text(
        f"taken {took}\n\nlink:\n" + "\n".join(changes) + f"\n\ntrace:\n{opened}\n\njournal:\n" + subprocess.run(
            ["/bin/sh", "-c", kept], capture_output=True, text=True, check=False).stdout)
    print(f"## {case} {turn}: before: state {before}; taken {took}; state at the end {lent_state}; flags (0x1 is up) {ups}; "
          f"{len(busy)} of {tunes} channel changes refused, first {busy[:1]}, last {busy[-1:]}\n{opened}", flush=True)


# --- how the machine is --------------------------------------------------------------

def timed(command: list[str], limit: float) -> float:
    """Seconds until the program ended, or -1. It is not waited for: it may never end."""
    start = time.monotonic()
    process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    while time.monotonic() - start < limit:
        if process.poll() is not None:
            return round(time.monotonic() - start, 3)
        time.sleep(0.01)
    return -1


def waiting() -> dict[str, tuple[str, int]]:
    """The tasks in state D, and how often each has been switched out."""
    found = {}
    for status in Path("/proc").glob("[0-9]*/task/[0-9]*/status"):
        try:
            text = status.read_text()
            if "\nState:\tD" in text:
                stack = (status.parent / "stack").read_text().split("\n")[:6]
                switches = sum(map(int, re.findall(r"ctxt_switches:\s*(\d+)", text)))
                found[status.parent.name] = (text.split("\n")[0][6:] + " " + " < ".join(s.split()[-1].split("+")[0] for s in stack if s), switches)
        except OSError:
            continue
    return found


KERNEL = re.compile(r"blocked for more than|rtnl|circular locking|inconsistent lock|BUG:|WARNING:|soft lockup|rcu.*stall|Oops", re.I)


def kernel_lines() -> list[str]:
    said = subprocess.run(["dmesg"], capture_output=True, text=True, check=False).stdout
    return [line for line in said.split("\n") if KERNEL.search(line)]


def health(thorough: bool) -> None:
    answer: dict[str, object] = {"ip route": timed(["ip", "route"], 2), "ip link": timed(["ip", "link"], 2)}
    first = waiting()
    if thorough and first:
        time.sleep(31)
        later = waiting()
        answer["stuck"] = [f"{t} {later[t][0]}" for t in first if t in later and later[t][1] == first[t][1]]
    else:
        answer["waiting now"] = [f"{t} {what}" for t, (what, _) in first.items()]
    lines = kernel_lines()
    known = WORK / "known"
    seen = set(known.read_text().split("\n")) if known.exists() else set()
    answer["kernel"] = [line for line in lines if line not in seen][-40:]
    if thorough:
        known.write_text("\n".join(lines))
        stats = Path("/proc/lockdep_stats")
        if stats.exists():
            answer["lock checking on"] = re.search(r"debug_locks:\s*(\d)", stats.read_text())[1] == "1"
    print(json.dumps(answer))


def main() -> None:
    WORK.mkdir(exist_ok=True)
    what = sys.argv[1]
    if what == "lab":
        lab()
    elif what == "question":
        question(float(sys.argv[2]), sys.argv[3:])
    elif what in ("health", "health-thorough"):
        health(what == "health-thorough")
    else:
        try:
            if what.startswith("sweep"):
                load_sweep(what.split(".")[1], sys.argv[3], sys.argv[4:])
            else:
                {"seed": load_seed, "links": load_links, "namespaces": load_namespaces, "containers": load_containers}[what](time.time() + float(sys.argv[2]))
        except SystemExit as error:
            count("DID NOT RUN", str(error))
        (WORK / f"{what}.json").write_text(json.dumps({"counts": COUNTS, "notes": NOTES}))


main()
