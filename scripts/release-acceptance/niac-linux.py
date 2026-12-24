"""NIAC's main updates itself to the next release under systemd, and that release stays."""

import json
import secrets
import subprocess
import sys
import time
from pathlib import Path

DATA = "/var/lib/niac/.niac"
KEPT = f"{DATA}/library/networks/kept.yaml"
RPM = sys.argv[1] == "rpm_by_trigger"  # in a Fedora container called niac
INTO = ["podman", "exec", "-i", "niac"] if RPM else []
PASSWORD = f"{secrets.token_urlsafe(18)}-Aa1"  # never printed
failed: list[str] = []


def sh(script: str, timeout: int = 600, stdin: str = "") -> tuple[int, str]:
    run = subprocess.run(["sudo", *INTO, "bash", "-c", script], input=stdin, capture_output=True, text=True, timeout=timeout, check=False)
    return run.returncode, (run.stdout + run.stderr).strip()


def check(good: bool, what: str, detail: object = "") -> None:
    print(time.strftime("%H:%M:%S"), "PASS" if good else "FAIL", what, "" if good else f"\n    {str(detail)[-1500:]}", flush=True)
    if not good:
        failed.append(what)


def up(release: str) -> bool:
    for _ in range(90):
        if f'"{release}"' in sh("curl -sk -m 2 https://127.0.0.1:8445/__version")[1]:
            return True
        time.sleep(1)
    return False


def pid() -> str:
    return sh("systemctl show niac -p MainPID --value")[1]


def on() -> str:
    if RPM:
        return sh("rpm -q --qf '%{VERSION} ii' niac")[1]
    return sh("dpkg-query -W -f '${Version} ${db:Status-Abbrev}' niac")[1].strip()


def status() -> str:
    return sh(f"cat {DATA}/update-status.json")[1]


def unfinished() -> str:
    return sh("find /var/lib -maxdepth 4 -path '*-update-*' -name attempt.json")[1]


def setup_pending() -> bool:
    """Whether the running service still asks for its first account."""
    return "Setup pending" in sh(f"journalctl _PID={pid()} --no-pager -o cat")[1]


def holds(when: str) -> None:
    check(not setup_pending(), f"{when}: the administrator is still there")
    got = (on(), sh(f"cat {KEPT}")[1], unfinished())
    check(got == ("0.163.0 ii", "mine", ""), f"{when}: 0.163.0 is on with the data, and nothing is unfinished", got)


if RPM:
    print("      container:", sh("systemctl is-system-running --wait; . /etc/os-release; echo $PRETTY_NAME")[1], flush=True)
code, out = sh("rpm -i /rel/v0.162.0/*.rpm" if RPM else "DEBIAN_FRONTEND=noninteractive dpkg -i /rel/v0.162.0/niac_0.162.0_amd64.deb")
check(code == 0 and up("0.162.0"), "main's package installs, and answers", out)
# As DEPLOYMENT.md says: the service stopped, and as its own account. The password is of this run only.
sh("systemctl stop niac")
code, out = sh(f"sudo -H -u niac niac setup --data-dir {DATA} --password-stdin --updates off", stdin=f"{PASSWORD}\n")
sh("systemctl start niac")
check("created" in out and up("0.162.0"), "it is set up", out)
check(not setup_pending(), "main has its administrator", out)
if failed:
    sys.exit(1)  # without an administrator NIAC rightly refuses to update
sh(f"mkdir -p $(dirname {KEPT}); echo mine > {KEPT}; chown -R niac:niac {DATA}/library")

if sys.argv[1] == "by_hand":
    code, out = sh("niac update --source /rel")
    print("     ", out[-600:], flush=True)
    check(code == 0, "`niac update` as an administrator ends well", f"exited {code}")
else:
    code, out = sh("niac update --mode check --source /rel")
    check(code == 0, "the source is saved", out)
    if RPM:  # no browser reaches into the container
        ask = json.dumps({"action": "install", "trigger": "request", "requestedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "by": "admin"})
        sh(f"umask 077; echo '{ask}' > {DATA}/.ask; chown niac:niac {DATA}/.ask; mv {DATA}/.ask {DATA}/update-request.json")
    else:
        body = {"mode": "update", "product": "niac", "origin": "https://localhost:8445", "username": "admin",
                "password": PASSWORD, "ignoreCertificate": True}
        run = subprocess.run(["node", "browser.ts"], cwd=Path(__file__).parent, input=json.dumps(body),
                             capture_output=True, text=True, timeout=400, check=False)
        check(run.returncode == 0, "Install is pressed in Settings, confirmed with the password, and accepted", run.stdout + run.stderr)
    until = time.monotonic() + 240
    while time.monotonic() < until and '"installed"' not in status():
        time.sleep(2)
    print("     ", sh("journalctl -u niac-update.service --no-pager -o cat | tail -n 6")[1], flush=True)
check(up("0.163.0"), "main updated itself, and the next release answers", status())
check('"installed"' in status(), "the status says installed", status())
holds("the update")
was = pid()
time.sleep(180)
check(pid() == was and up("0.163.0"), "three minutes later the same process answers", f"{was} {pid()}")
sh("systemctl restart niac")
check(up("0.163.0"), "after a restart of the service it answers again", status())
code, out = sh("systemctl start niac-update-boot.service")
check(code == 0, "the run after a start ends well", out)
holds("after the restart")
print("ALL PASSED" if not failed else "FAILED: " + "; ".join(failed))
sys.exit(bool(failed))
