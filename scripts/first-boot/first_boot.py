#!/usr/bin/env python3
"""Installs a package into a cloud image, boots the image, and asks the service from outside.

    sudo python3 first_boot.py --system fedora --packages DIR --work DIR

The package goes in with a chroot, where systemd does not run. The image then boots for
the first time in QEMU with KVM, twice, and a second copy of it boots once. No setup code,
certificate or identity is printed.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import re
import shutil
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

IMAGES = {
    "fedora": ("https://dl.fedoraproject.org/pub/fedora/linux/releases/44/Cloud/x86_64/images/",
               "Fedora-Cloud-Base-Generic-44-1.7.x86_64.qcow2", "Fedora-Cloud-44-1.7-x86_64-CHECKSUM"),
    "ubuntu": ("https://cloud-images.ubuntu.com/releases/24.04/release/", "ubuntu-24.04-server-cloudimg-amd64.img", "SHA256SUMS"),
}
PORTS = {"seed": 8443, "stem": 8444}
SSH_PORT = 2222
HERE = Path(__file__).resolve().parent
TRIAL = "sudo systemctl stop seed; sudo -u seed env -C /var/lib/seed seed license trial 2>&1; sudo systemctl start seed"
TRIAL_FILE = "$(sudo find /etc/seed /var/lib/seed -name .license)"
RESULTS: list[bool] = []


def check(ok: bool, what: str, detail: str = "") -> bool:
    print(f"{'PASS' if ok else 'FAIL'}  {what}", flush=True)
    if not ok and detail:
        print("      " + detail.strip().replace("\n", "\n      "), flush=True)
    RESULTS.append(ok)
    return ok


def run(*command: str | Path, timeout: int = 900) -> str:
    done = subprocess.run([str(c) for c in command], capture_output=True, text=True, timeout=timeout)
    if done.returncode:
        raise RuntimeError(f"{command[0]} ended with {done.returncode}: {(done.stdout + done.stderr)[-1500:]}")
    return done.stdout


def download(system: str, work: Path) -> Path:
    base, name, sums = IMAGES[system]
    image = work / name
    run("curl", "-fsSL", "--retry", "3", "-o", image, base + name)
    listed = run("curl", "-fsSL", "--retry", "3", base + sums)
    found = re.search(rf"SHA256 \({re.escape(name)}\) = ([0-9a-f]{{64}})", listed) or re.search(rf"^([0-9a-f]{{64}}) [ *]{re.escape(name)}$", listed, re.M)
    with image.open("rb") as file:
        actual = hashlib.file_digest(file, "sha256").hexdigest()
    if not found or found[1] != actual:
        raise RuntimeError(f"the checksum of {name} is not the published one")
    print(f"{name}: sha256 {actual}, as published", flush=True)
    raw = work / f"{system}.raw"
    run("qemu-img", "convert", "-O", "raw", image, raw)
    return raw


@contextlib.contextmanager
def mounted(raw: Path, root: Path):
    """The image's file system, with what a package manager needs, and no running systemd."""
    root.mkdir(exist_ok=True)
    loop = run("losetup", "--find", "--show", "--partscan", raw).strip()
    mounts: list[Path] = []

    def mount(*arguments: str | Path) -> None:
        run("mount", *arguments)
        mounts.append(Path(arguments[-1]))

    try:
        run("udevadm", "settle")
        parts = json.loads(run("lsblk", "--json", "--bytes", "-o", "PATH,FSTYPE,SIZE", loop))["blockdevices"]
        flat = [p for d in parts for p in (d, *d.get("children", []))]
        system = max((p for p in flat if p["fstype"] in ("btrfs", "ext4")), key=lambda p: int(p["size"]))
        if system["fstype"] == "btrfs":
            mount("-o", "subvol=root", system["path"], root)
            for line in (root / "etc/fstab").read_text().splitlines():
                field = line.split()
                if len(field) > 3 and field[2] == "btrfs" and field[1] != "/":
                    subvolume = re.search(r"subvol=/?([^,]+)", field[3])
                    if subvolume:
                        mount("-o", f"subvol={subvolume[1]}", system["path"], root / field[1].lstrip("/"))
        else:
            mount(system["path"], root)
        mount("-t", "proc", "proc", root / "proc")
        mount("--bind", "/dev", root / "dev")
        mount("-t", "tmpfs", "tmpfs", root / "run")
        # Both images name a resolver under /run.
        for name in ("stub-resolv.conf", "resolv.conf"):
            (root / "run/systemd/resolve").mkdir(parents=True, exist_ok=True)
            shutil.copy("/run/systemd/resolve/resolv.conf", root / "run/systemd/resolve" / name)
        # Fedora's has none before its first boot.
        resolver = root / "etc/resolv.conf"
        lent = not resolver.is_symlink() and not resolver.exists()
        if lent:
            shutil.copy("/run/systemd/resolve/resolv.conf", resolver)
        yield root
        if lent:
            resolver.unlink(missing_ok=True)
    finally:
        for place in reversed(mounts):
            run("umount", place)
        run("losetup", "--detach", loop)


def install(system: str, product: str, raw: Path, package: Path, root: Path) -> None:
    label = f"{system}: {product}"
    with mounted(raw, root):
        shutil.copy(package, root / "run" / package.name)
        if system == "fedora":
            command = f"dnf install -y /run/{package.name}"
        else:
            command = f"export DEBIAN_FRONTEND=noninteractive; apt-get update -q && apt-get install -y -q /run/{package.name}"
        done = subprocess.run(["chroot", str(root), "/bin/sh", "-c", command], capture_output=True, text=True, timeout=900)
        check(done.returncode == 0, f"{label}: the package goes into the image", (done.stdout + done.stderr)[-2500:])
        said = [line for line in (done.stdout + done.stderr).splitlines() if "systemd is not running" in line or "not started" in line]
        print(f"      it says: {said}", flush=True)
        check(not (root / "run/systemd/system").exists(), f"{label}: systemd does not run in the image while it is built")
        inside = [p.name for p in Path("/proc").iterdir() if p.name.isdigit() and str(root) in readlink(p / "root")]
        check(not inside, f"{label}: no program is left running in the image")
        # What the package itself does not own. Stem writes a settings file without values.
        owner = "rpm -qf" if system == "fedora" else "dpkg -S"
        extra = chroot(root, f"""for f in $(find /var/lib/{product} /etc/{product} /var/log/{product} -type f 2>/dev/null); do
[ "$f" = /etc/{product}/environment ] || {owner} "$f" >/dev/null 2>&1 || echo "$f"; done""").split()
        check(not extra, f"{label}: the build leaves only the package's own files", f"{len(extra)} more")
        identity = (root / "etc/machine-id").read_text().strip() if (root / "etc/machine-id").exists() else ""
        print(f"      the image's machine ID: {'set' if re.fullmatch('[0-9a-f]{32}', identity) else identity or 'empty'}", flush=True)
        if system == "fedora":
            # As every tool that builds such an image does it: this machine has no SELinux.
            chroot(root, "setfiles -F -m -e /proc -e /dev -e /sys -e /run /etc/selinux/targeted/contexts/files/file_contexts /")
            print("      " + " ".join(run("getfattr", "--absolute-names", "-n", "security.selinux", "--only-values", root / f"usr/bin/{product}").strip("\0").split()), flush=True)


def readlink(path: Path) -> str:
    try:
        return str(path.readlink())
    except OSError:
        return ""


def chroot(root: Path, command: str) -> str:
    return run("chroot", root, "/bin/sh", "-c", command)


class Machine:
    """One copy of the image, in QEMU."""

    def __init__(self, name: str, raw: Path, system: str, product: str, work: Path, number: int) -> None:
        self.label, self.product, self.port, self.work = f"{system}: {product}", product, PORTS[product], work
        self.key = work / "key"
        if not self.key.exists():
            run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", self.key)
        disk, seed, self.console = work / f"{name}.qcow2", work / f"{name}-seed.iso", work / f"{name}.console"
        run("qemu-img", "create", "-q", "-f", "qcow2", "-F", "raw", "-b", raw, disk, "12G")
        (work / "user-data").write_text(f"#cloud-config\nusers:\n  - name: tester\n    sudo: ALL=(ALL) NOPASSWD:ALL\n"
                                        f"    ssh_authorized_keys: ['{self.key.with_suffix('.pub').read_text().strip()}']\n")
        (work / "meta-data").write_text(f"instance-id: {name}\nlocal-hostname: copy{number}\n")
        run("cloud-localds", seed, work / "user-data", work / "meta-data")
        self.started = time.monotonic()
        self.process = subprocess.Popen([
            "qemu-system-x86_64", "-enable-kvm", "-cpu", "host", "-smp", "2", "-m", "3072", "-display", "none",
            "-drive", f"file={disk},if=virtio", "-drive", f"file={seed},if=virtio,format=raw,readonly=on",
            "-netdev", f"user,id=n,hostfwd=tcp:127.0.0.1:{self.port}-:{self.port},hostfwd=tcp:127.0.0.1:{SSH_PORT}-:22",
            "-device", f"virtio-net-pci,netdev=n,mac=52:54:00:12:34:{number:02x}", "-serial", f"file:{self.console}"])

    def get(self, path: str) -> tuple[int, str]:
        context = ssl._create_unverified_context()  # noqa: S323 - its certificate is its own
        try:
            with urllib.request.urlopen(f"https://localhost:{self.port}{path}", timeout=5, context=context) as response:
                return response.status, response.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, ""
        except OSError as error:
            return 0, str(error)

    def answers(self, when: str, limit: int = 300) -> bool:
        """Before anything is done inside: the service has to be there by itself."""
        end, got = time.monotonic() + limit, (0, "")
        while time.monotonic() < end and self.process.poll() is None:
            got = self.get("/__version")
            if got[0] == 200:
                break
            time.sleep(2)
        ok = check(got[0] == 200, f"{self.label}: it answers over HTTPS {when}, untouched" if "boot" in when else f"{self.label}: it answers {when}", got[1])
        if ok:
            print(f"      {time.monotonic() - self.started:.0f} s after power-on; {json.loads(got[1]).get('version')}", flush=True)
        return ok

    def ssh(self, command: str) -> str:
        done = subprocess.run(["ssh", "-i", str(self.key), "-p", str(SSH_PORT), "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
                               "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=5", "tester@localhost", command], capture_output=True, text=True, timeout=120)
        return done.stdout.strip() if done.returncode != 255 else ""

    def reachable(self) -> bool:
        end = time.monotonic() + 240
        while time.monotonic() < end:
            if self.ssh("echo here") == "here":
                return True
            time.sleep(3)
        return check(False, f"{self.label}: the machine lets the test in", self.console.read_text(errors="replace")[-1500:])

    def certificate(self) -> str:
        return hashlib.sha256(ssl.get_server_certificate(("localhost", self.port)).encode()).hexdigest()

    def identity(self) -> str:
        """The Device ID as the program shows it. Seed shows one only with a license, so for Seed
        this is the tier: its trial is sealed with the Device ID and opens on no other computer."""
        if self.product == "stem":
            # Without an administrator the service does not say, so the program is asked while it is stopped.
            said = self.ssh("sudo systemctl stop stem; sudo -u stem env -C /var/lib/stem stem license 2>&1; sudo systemctl start stem")
            found = re.search(r"Device ID:\s*(\S+)", said)
        else:
            said = self.ssh("sudo -u seed env -C /var/lib/seed seed license status 2>&1")
            found = re.search(r"Tier:\s*(Trial)", said)
        self.answers("after it was asked for its Device ID", 60)
        if not found:
            print(f"      no Device ID in: {said[:300]}", flush=True)
        return found[1] if found else ""

    def service(self, when: str) -> None:
        unit = f"{self.product}.service"
        state = self.ssh(f"systemctl is-enabled {unit}; systemctl is-active {unit}; systemctl show -P NRestarts {unit}").split()
        check(state[:2] == ["enabled", "active"], f"{self.label}: the service is enabled and active {when}",
              f"{state}\n" + self.ssh(f"sudo journalctl --no-pager -n 25 -o cat -u {unit} | grep -vi code"))
        preset = self.ssh(f"sed -n 's/^enable //p' /usr/lib/systemd/system-preset/80-{self.product}.preset").split()
        off = [u for u in preset if self.ssh(f"systemctl is-enabled {u}") != "enabled"]
        check(bool(preset) and not off, f"{self.label}: all {len(preset)} units of its preset are enabled {when}", str(off))
        failed = self.ssh(f"systemctl --failed --plain --no-legend | grep -c {self.product}")
        check(failed == "0", f"{self.label}: none of its units has failed {when}", self.ssh("systemctl --failed --plain --no-legend"))
        print(f"      restarts by systemd: {state[2:]}; SELinux: {self.ssh('getenforce 2>/dev/null') or 'none'}; "
              f"denials: {self.ssh(f'sudo journalctl -b --no-pager | grep -i avc | grep -c {self.product}')}", flush=True)

    def setup(self, when: str) -> None:
        got = json.loads(run("node", HERE / "page.ts", f"https://localhost:{self.port}/"))
        check(got["ok"], f"{self.label}: the setup page comes up {when}", got.get("error", ""))
        # Not printed: only that there is one, whose it is, and that a link can be made of it.
        code = self.ssh(f"sudo find /var/lib/{self.product} -name setup-code -size +0 -printf '%m %u\\n'")
        check(code == f"600 {self.product}", f"{self.label}: the setup code is there, for the service's account only, {when}", code)
        link = self.ssh(f"sudo {self.product} setup link --wait 30s >/dev/null 2>&1; echo $?")
        check(link == "0", f"{self.label}: `{self.product} setup link` works {when}", link)

    def reboot(self) -> None:
        boot = self.ssh("cat /proc/sys/kernel/random/boot_id")
        self.started = time.monotonic()
        self.ssh("sudo systemctl reboot")
        end = time.monotonic() + 240
        while time.monotonic() < end:
            time.sleep(3)
            if self.ssh("cat /proc/sys/kernel/random/boot_id") not in ("", boot):
                return
        check(False, f"{self.label}: the machine comes back after a restart", self.console.read_text(errors="replace")[-1500:])

    def off(self) -> None:
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.ssh("sudo systemctl poweroff")
            self.process.wait(60)
        self.process.kill()
        self.process.wait()


def wait_up(machine: Machine) -> None:
    """Seed was stopped for its trial."""
    end = time.monotonic() + 60
    while time.monotonic() < end and machine.get("/__version")[0] != 200:
        time.sleep(1)


def prove(system: str, product: str, base: Path, package: Path, work: Path) -> None:
    label = f"{system}: {product}"
    raw = work / f"{system}-{product}.raw"
    run("cp", "--sparse=always", base, raw)
    print(f"\n== {label}: {package.name}", flush=True)
    install(system, product, raw, package, work / "root")

    first = Machine(f"{system}-{product}-1", raw, system, product, work, 1)
    try:
        if not first.answers("on the very first boot") and first.process.poll() is not None:
            return
        if not first.reachable():
            return
        first.service("on the first boot")
        first.setup("on the first boot")
        if product == "seed":
            print("      trial: " + " ".join(first.ssh(TRIAL).split())[:200], flush=True)
        wait_up(first)
        before = first.certificate(), first.identity(), first.ssh("cat /etc/machine-id")
        trial = first.ssh(f"sudo base64 -w0 {TRIAL_FILE}") if product == "seed" else ""
        first.reboot()
        first.answers("after a second boot")
        first.service("after a second boot")
        first.setup("after a second boot")
        after = first.certificate(), first.identity(), first.ssh("cat /etc/machine-id")
        check(bool(before[2]) and before[2] == after[2], f"{label}: the second boot has the same machine ID")
        check(before[0] == after[0], f"{label}: the second boot has the same certificate")
        check(bool(before[1]) and before[1] == after[1], f"{label}: the second boot has the same Device ID", f"known: {[bool(before[1]), bool(after[1])]}")
    finally:
        first.off()

    other = Machine(f"{system}-{product}-2", raw, system, product, work, 2)
    try:
        if other.answers("on the first boot of another copy") and other.reachable():
            if product == "seed":
                other.ssh(TRIAL)
            wait_up(other)
            copy = other.certificate(), other.identity(), other.ssh("cat /etc/machine-id")
            if product == "seed":
                # Its own trial opens. The one of the first copy must not.
                other.ssh(f"sudo systemctl stop seed; echo {trial} | base64 -d | sudo -u seed tee {TRIAL_FILE} >/dev/null")
                said = other.ssh("sudo -u seed env -C /var/lib/seed seed license status 2>&1; sudo systemctl start seed")
                check(bool(trial) and "Tier:" in said and "Trial" not in said, f"{label}: the first copy's trial does not open on another copy", said[:300])
                before, copy = (before[0], "first", before[2]), (copy[0], "other", copy[2])
            equal = sum(a == b for a, b in zip(before, copy, strict=True) if a)
            check(equal == 0 and all(copy) and all(before), f"{label}: another copy of the image is an installation of its own",
                  f"{equal} equal, {copy.count('')} not known")
    finally:
        other.off()
    raw.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--system", choices=sorted(IMAGES), required=True)
    parser.add_argument("--product", choices=sorted(PORTS), action="append")
    parser.add_argument("--packages", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    args = parser.parse_args()
    args.work.mkdir(parents=True, exist_ok=True)
    base = download(args.system, args.work.resolve())
    for product in args.product or PORTS:
        (package,) = args.packages.rglob(f"{product}*{'.x86_64.rpm' if args.system == 'fedora' else '_amd64.deb'}")
        try:
            prove(args.system, product, base, package, args.work.resolve())
        except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as error:
            check(False, f"{args.system}: {product}: the test ran to its end", str(error))
    print(f"\n{args.system}: {sum(RESULTS)} passed, {len(RESULTS) - sum(RESULTS)} failed", flush=True)
    return 0 if all(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
