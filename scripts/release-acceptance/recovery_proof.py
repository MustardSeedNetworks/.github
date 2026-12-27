#!/usr/bin/env python3
"""Measures how a product comes back on Fedora 45 after an update that rpm refused.

It prints what it finds and judges nothing. Each case starts from a new container.
"""
import json
import sys
import time

import linux
from common import plain

fedora = linux.DISTROS["fedora"]
fedora["containerfile"] = str(fedora["containerfile"]).replace("fedora:44", "fedora:45")


def state(run, product, kept, when):
    """What runs, what is installed, whether the data is there and whether the sign-in works."""
    service = product.service
    active = run.sh(f"systemctl is-active {service}").stdout.strip()
    rpm = run.sh(f"rpm -q {product.package}").stdout.strip()
    binary = run.sh(f"{product.binary} version 2>&1 | head -1").stdout.strip()
    now = run.version(product)
    data = run.sh(kept).returncode == 0
    signed = run.browser(mode="signin", username=run.usernames.get(product.name, "admin"), origin=f"https://{run.host}:{product.port}") if now else {"ok": False}
    left = run.sh(f"ls -dA /var/lib/.{product.binary}-update-* 2>/dev/null").stdout.split()
    print(f"FOUND {product.name} | {when} | {active} | answers {now or 'nothing'} | {rpm} | binary {binary} | data {'kept' if data else 'GONE'} | "
          f"sign-in {'works' if signed['ok'] else 'FAILS'} | {len(left)} update folders", flush=True)
    if now and not signed["ok"]:
        print("     ", json.dumps(signed)[:600], flush=True)


def do(run, product, what, command, lines=6):
    done = run.sh(command, timeout=1200)
    said = (done.stdout + done.stderr).strip().splitlines()
    print(f"DID   {product.name} | {what} | exit {done.returncode}", *(f"      {line[:500]}" for line in said[-lines:]), sep="\n", flush=True)


def log(run, product, unit, lines=6):
    do(run, product, f"log of {unit}", f"journalctl --no-pager -o cat -n {lines} -u {unit}", lines)


def prepare(run, product):
    run.start()
    run.first_run(product, run.install([product], 0))
    kept = run.mark(product)
    state(run, product, kept, "before")
    return kept


def by_hand(run, product, kept, update):
    """The new release with dnf alone, then the next updates."""
    do(run, product, "dnf install", f"dnf install -y {run.package(product, 1)}/* 2>&1", 4)
    up = run.wait_up(product)
    state(run, product, kept, f"after dnf install, {'came up' if up else 'did not come up'} by itself")
    if not up:
        do(run, product, "start", f"systemctl start {product.service} 2>&1; systemctl status --no-pager {product.service} | tail -8", 10)
        run.wait_up(product)
        state(run, product, kept, "after dnf install and start")
    do(run, product, "the next update", update)
    time.sleep(5)
    run.wait_up(product)
    state(run, product, kept, "after the next update")
    for unit in (f"{product.service}-update", f"{product.service}-update-boot"):
        do(run, product, unit, f"systemctl start {unit}.service 2>&1")
        log(run, product, unit, 4)
    do(run, product, "restart", f"systemctl restart {product.service} 2>&1")
    run.wait_up(product)
    state(run, product, kept, "after the nightly run, the boot run and a restart")


def measure(run, releases, _manual):
    for product in run.products:
        update = f"{product.binary} update --source {releases} 2>&1"
        print(f"\n=== {product.name}: {' -> '.join(map(plain, run.versions[product.name][:2]))}\n--- failed update, then start", flush=True)
        kept = prepare(run, product)
        do(run, product, "update", update, 3)
        state(run, product, kept, "right after the failed update")
        time.sleep(30)
        state(run, product, kept, "30 s later")
        do(run, product, "start", f"systemctl start {product.service} 2>&1; systemctl status --no-pager {product.service} | tail -8", 10)
        run.wait_up(product)
        state(run, product, kept, "after start")

        print("--- failed update, then dnf install", flush=True)
        kept = prepare(run, product)
        do(run, product, "update", update, 1)
        by_hand(run, product, kept, update)

        print("--- automatic, one run of the timer, a second update, then dnf install", flush=True)
        kept = prepare(run, product)
        do(run, product, "automatic updates on", f"{product.binary} update --mode automatic --source {releases} 2>&1")
        unit = f"{product.service}-update"
        do(run, product, "the timer comes in ten seconds", f"""mkdir -p /etc/systemd/system/{unit}.timer.d
printf '[Timer]\\nOnCalendar=\\nOnActiveSec=10s\\nRandomizedDelaySec=0\\nAccuracySec=1s\\n' > /etc/systemd/system/{unit}.timer.d/soon.conf
systemctl daemon-reload; systemctl restart {unit}.timer; systemctl is-active {unit}.timer
for _ in $(seq 60); do systemctl show -p ExecMainExitTimestamp --value {unit}.service | grep -q . && break; sleep 2; done
systemctl show -p Result,ExecMainStatus {unit}.service""")
        log(run, product, unit)
        state(run, product, kept, "after the automatic run")
        do(run, product, "a second update", update, 3)
        state(run, product, kept, "after the second update")
        by_hand(run, product, kept, update)


linux.Acceptance.clean_install = linux.Acceptance.upgrade = lambda *_, **__: None
linux.Acceptance.update_itself = measure
linux.required = lambda *_, **__: []
sys.exit(linux.main())
