#!/usr/bin/env python3
"""Puts network load on a Fedora 45 virtual machine and records how it answers.

    sudo python3 run.py --plan seed+links,seed+links+namespaces+containers --minutes 10 --seed seed.rpm --work DIR

The results are written to DIR/results; the log only says how far it is.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = "https://dl.fedoraproject.org/pub/fedora/linux/releases/45/Cloud/x86_64/images/"
IMAGE, SUMS = "Fedora-Cloud-Base-Generic-45-1.4.x86_64.qcow2", "Fedora-Cloud-45-1.4-x86_64-CHECKSUM"
PORT = 2222
PACKAGES = "hostapd wpa_supplicant NetworkManager-wifi dnsmasq iw tcpdump podman wireless-regdb"

HOLD = r"""
#include <linux/module.h>
#include <linux/rtnetlink.h>
#include <linux/delay.h>
static int __init hold_init(void) { rtnl_lock(); msleep(100000); rtnl_unlock(); return -EAGAIN; }
module_init(hold_init);
MODULE_LICENSE("GPL");
"""


ORDER = r"""
#include <linux/module.h>
#include <linux/mutex.h>
static DEFINE_MUTEX(a);
static DEFINE_MUTEX(b);
static int __init order_init(void)
{
	mutex_lock(&a); mutex_lock(&b); mutex_unlock(&b); mutex_unlock(&a);
	mutex_lock(&b); mutex_lock(&a); mutex_unlock(&a); mutex_unlock(&b);
	return -EAGAIN;
}
module_init(order_init);
MODULE_LICENSE("GPL");
"""


class Record:
    def __init__(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.folder = folder
        self.file = (folder / "record.txt").open("a")

    def __call__(self, what: str) -> None:
        self.file.write(f"{time.strftime('%H:%M:%S')} {what}\n")
        self.file.flush()


def say(what: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} {what}", flush=True)


def run(*command: str | Path, timeout: int = 900) -> str:
    done = subprocess.run([str(c) for c in command], capture_output=True, text=True, timeout=timeout, check=False)
    if done.returncode:
        raise RuntimeError(f"{command[0]} ended with {done.returncode}: {(done.stdout + done.stderr)[-1500:]}")
    return done.stdout


class Machine:
    def __init__(self, work: Path, record: Record) -> None:
        self.work, self.record = work, record
        self.key, self.console = work / "key", record.folder / "console.txt"
        image = work / IMAGE
        run("curl", "-fsSL", "--retry", "3", "-o", image, BASE + IMAGE)
        listed = re.search(rf"SHA256 \({re.escape(IMAGE)}\) = (\w+)", run("curl", "-fsSL", "--retry", "3", BASE + SUMS))
        with image.open("rb") as file:
            if not listed or hashlib.file_digest(file, "sha256").hexdigest() != listed[1]:
                raise RuntimeError("the image's checksum is not the published one")
        run("qemu-img", "resize", image, "20G")
        run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", self.key)
        (work / "user-data").write_text("#cloud-config\nusers:\n  - name: tester\n    sudo: ALL=(ALL) NOPASSWD:ALL\n"
                                        f"    ssh_authorized_keys: ['{self.key.with_suffix('.pub').read_text().strip()}']\n")
        (work / "meta-data").write_text("instance-id: load\nlocal-hostname: load\n")
        run("cloud-localds", work / "seed.iso", work / "user-data", work / "meta-data")
        self.process = subprocess.Popen([
            "qemu-system-x86_64", "-enable-kvm", "-cpu", "host", "-smp", "4", "-m", "8192", "-display", "none",
            "-drive", f"file={image},if=virtio", "-drive", f"file={work / 'seed.iso'},if=virtio,format=raw,readonly=on",
            "-netdev", f"user,id=n,hostfwd=tcp:127.0.0.1:{PORT}-:22", "-device", "virtio-net-pci,netdev=n",
            "-serial", f"file:{self.console}", "-monitor", f"unix:{work / 'monitor'},server,nowait"])

    def options(self, flag: str) -> list[str]:
        return ["-i", str(self.key), flag, str(PORT), "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
                "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=10"]

    def ssh(self, command: str, timeout: float = 60) -> tuple[int, str]:
        """255 if the machine did not let anybody in, 124 if it did not answer in time."""
        try:
            done = subprocess.run(["ssh", *self.options("-p"), "tester@localhost", command], capture_output=True, text=True, timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            return 124, ""
        return done.returncode, (done.stdout + done.stderr).strip()

    def must(self, command: str, timeout: float = 600) -> str:
        code, said = self.ssh(command, timeout)
        if code:
            raise RuntimeError(f"{command[:120]} ended with {code}: {said[-1500:]}")
        return said

    def up(self, not_boot: str = "") -> str:
        end = time.monotonic() + 300
        while time.monotonic() < end:
            code, boot = self.ssh("cat /proc/sys/kernel/random/boot_id", 20)
            if code == 0 and boot != not_boot:
                return boot
            time.sleep(3)
        raise RuntimeError("the machine is not there")

    def sysrq(self, key: str) -> None:
        with socket.socket(socket.AF_UNIX) as monitor:
            monitor.connect(str(self.work / "monitor"))
            monitor.sendall(f"sendkey alt-sysrq-{key}\n".encode())
            time.sleep(1)

    def prepare(self, seed: Path, steps: list[str], debug: bool, version: str) -> None:
        boot = self.up()
        plan = "+".join(steps)
        files = [HERE / "guest.py", HERE / "sweep.sh"] + ([seed] if "seed" in plan else [])
        run("scp", *self.options("-P"), *files, "tester@localhost:/var/tmp/")
        kind = "kernel-debug" if debug else "kernel"
        kernel = " ".join(f"{kind}{part}-{version}" for part in ("", "-core", "-modules", "-modules-core", "-modules-internal"))
        extra = f" gcc make {kind}-devel-{version}" if "control" in plan else ""
        package = f" /var/tmp/{seed.name}" if "seed" in plan else ""
        # All of it: with only some packages new, zstd refuses its library and no initramfs is built.
        self.must("sudo dnf upgrade -y --refresh --exclude='kernel*'", 1200)
        self.must(f"sudo dnf install -y {kernel} {PACKAGES}{extra}{package}", 1200)
        full = f"{version}.x86_64{'+debug' if debug else ''}"
        # The package does not always leave an initramfs on this image.
        self.must(f"sudo test -s /boot/initramfs-{full}.img || sudo dracut --force /boot/initramfs-{full}.img {full}", 300)
        self.must(f"sudo test -s /boot/initramfs-{full}.img && sudo grubby --set-default /boot/vmlinuz-{full} && sudo grubby --info /boot/vmlinuz-{full} | grep initrd && sync")
        self.must("printf 'kernel.hung_task_timeout_secs=30\\nkernel.hung_task_warnings=-1\\nkernel.sysrq=1\\nkernel.printk=7 4 1 7\\n' | sudo tee /etc/sysctl.d/90-load.conf")
        if "containers" in plan:
            self.must("mkdir -p /var/tmp/image && printf 'FROM registry.fedoraproject.org/fedora:45\\nRUN dnf install -y systemd && dnf clean all\\nCMD [\"/sbin/init\"]\\n' "
                      "> /var/tmp/image/Containerfile && sudo podman build -q -t load-init /var/tmp/image", 600)
        self.ssh("sudo systemctl reboot", 20)
        self.up(boot)
        running = self.must("uname -r")
        say(f"kernel {running}")
        if not running.startswith(version) or running.endswith("+debug") != debug:
            raise RuntimeError(f"the machine runs {running}")
        self.record(self.must("uname -r; rpm -q NetworkManager wpa_supplicant hostapd podman; sysctl kernel.hung_task_timeout_secs kernel.sysrq; cat /proc/cmdline"))
        self.record(self.must("sudo python3 /var/tmp/guest.py lab", 180))
        self.record(f"before any load: {self.health(thorough=True)[1]}")

    def health(self, thorough: bool) -> tuple[bool, str]:
        start = time.monotonic()
        code, said = self.ssh(f"sudo python3 /var/tmp/guest.py health{'-thorough' if thorough else ''}", 90 if thorough else 45)
        took = time.monotonic() - start - (31 if thorough and '"stuck"' in said else 0)
        if code:
            return False, f"a new login ended with {code} after {took:.0f} s {said[-300:]}"
        got = json.loads(said.splitlines()[-1])
        good = got["ip route"] >= 0 and got["ip link"] >= 0 and not got.get("stuck")
        return good, f"login and answers {took:.1f} s {json.dumps(got)}"

    def step(self, loads: list[str], seconds: int, rounds: int, pauses: str) -> bool:
        """Whether the machine is still well afterwards."""
        name = "+".join(loads)
        if "sweep" in name:
            seconds = 7500
        self.record(f"=== {name}, {seconds} s")
        for load in loads:
            self.must(f"sudo systemctl reset-failed load-{load} 2>/dev/null; sudo systemd-run --quiet --collect --unit=load-{load} python3 /var/tmp/guest.py {load} {seconds} {rounds} {pauses}")
        end, bad_since = time.monotonic() + seconds, 0.0
        while time.monotonic() < end + 150:
            good, what = self.health(thorough=False)
            self.record(f"{'ok ' if good else 'BAD'} {what}")
            if good:
                bad_since = 0.0
            elif not bad_since:
                bad_since = time.monotonic()
                # Asked again at once: a busy machine is not a stuck one.
                continue
            elif time.monotonic() - bad_since > 40:
                self.stuck(name)
                return False
            # 1 is grep's answer when no load is left; a machine that does not answer gives another one.
            if self.ssh("systemctl list-units --plain --no-legend 'load-*' | grep .", 20)[0] == 1:
                break
            time.sleep(15 if good else 3)
        good, what = self.health(thorough=True)
        self.record(f"{'WELL' if good else 'NOT WELL'} after {name}: {what}")
        if "sweep" in name:
            (self.record.folder / f"{name}.log").write_text(self.ssh("cat /var/tmp/load/sweep.log", 30)[1])
        for load in loads:
            self.record(f"{load}: " + self.ssh(f"sudo cat /var/tmp/load/{load}.json; sudo rm -f /var/tmp/load/{load}.json", 20)[1])
        if not good:
            self.stuck(name)
        return good

    def stuck(self, name: str) -> None:
        for key in ("w", "d"):
            self.sysrq(key)
            time.sleep(10)
        self.record(f"STUCK during {name}: sysrq w and d are on the console")
        time.sleep(45)
        good, what = self.health(thorough=True)
        self.record(f"a minute later: {'well' if good else 'not well'}: {what}")

    def module(self, name: str, code: str) -> None:
        (self.work / f"{name}.c").write_text(code)
        run("scp", *self.options("-P"), self.work / f"{name}.c", "tester@localhost:/var/tmp/")
        self.must(f"mkdir -p /var/tmp/{name} && cd /var/tmp/{name} && cp ../{name}.c . && echo 'obj-m := {name}.o' > Makefile && "
                  "make -C /lib/modules/$(uname -r)/build M=$PWD modules", 300)
        self.must(f"sudo sh -c 'nohup insmod /var/tmp/{name}/{name}.ko > /var/tmp/{name}/said 2>&1 &'")
        time.sleep(3)

    def hold(self) -> None:
        """Holds the kernel's network lock for 100 s. It has to be noticed."""
        self.record("=== control: the network lock is held for 100 s")
        self.module("hold", HOLD)
        good, what = self.health(thorough=True)
        self.record(f"control: {'NOT NOTICED' if good else 'noticed'}: {what}")
        self.stuck("control")
        time.sleep(60)
        self.record(f"insmod said: {self.ssh('cat /var/tmp/hold/said', 30)}; afterwards: {self.health(thorough=True)[1]}")

    def order(self) -> None:
        """Takes two locks in the wrong order. Lock checking has to report it; it is off from then on."""
        self.record("=== control: two locks in the wrong order")
        self.module("order", ORDER)
        said = self.health(thorough=True)[1]
        self.record(f"control: {'noticed' if 'circular locking' in said else 'NOT NOTICED'}: {said}; insmod said: {self.ssh('cat /var/tmp/order/said', 30)}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--plan", required=True)
    parser.add_argument("--minutes", type=float, default=10)
    parser.add_argument("--rounds", type=int, default=50, help="sweeps for each pause")
    parser.add_argument("--pauses", default="2 0 0.5 1 1.5 3 4 6 7 8 10", help="seconds between two sweeps")
    parser.add_argument("--debug", action="store_true", help="Fedora's kernel with lock checking")
    parser.add_argument("--kernel", default="7.3.11-300.fc45")
    parser.add_argument("--seed", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    args = parser.parse_args()
    work = args.work.resolve()
    record = Record(work / "results")
    machine = None
    try:
        machine = Machine(work, record)
        steps = args.plan.split(",")
        machine.prepare(args.seed, steps, args.debug, args.kernel)
        say("ready")
        for number, step in enumerate(steps, 1):
            say(f"step {number} of {len(steps)}")
            if step.startswith("question"):
                record(machine.must(f"sudo python3 /var/tmp/guest.py question 120 {step.partition(':')[2]}", 3000))
                run("scp", *machine.options("-P"), "tester@localhost:/var/tmp/load/question-*", record.folder)
            elif step in ("control-hold", "control-order"):
                (machine.hold if step == "control-hold" else machine.order)()
            elif not machine.step(step.split("+"), int(args.minutes * 60), args.rounds, args.pauses):
                break
        (record.folder / "dmesg.txt").write_text(machine.ssh("sudo dmesg", 60)[1])
        (record.folder / "journal.txt").write_text(machine.ssh("sudo journalctl -b --no-pager -u seed -u NetworkManager | grep -vi 'code' | tail -3000", 60)[1])
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as error:
        record(f"ENDED EARLY: {type(error).__name__}: {error}")
        say("ended early")
    finally:
        if machine:
            machine.process.kill()
    say("done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
