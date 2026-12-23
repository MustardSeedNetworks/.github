#!/usr/bin/env python3
"""cut-postinstall.py cut script|package <plist> <new file>
cut-postinstall.py watch script|package <plist> <new file> <package>

cut: kill a package's installation while it writes <plist>. The new file is so
large that writing it takes a while. Fails if the kill came before or after that.
It kills the product's updater, the installer, Apple's installd and
package_script_service, and all their children.

watch: install the package, and fail if <plist> is ever missing or has another
size than the old file or the new one, from the installer's start to its end.

script: the package's script writes it, in place or beside it and renamed. The
kill has to find one of these half written.

package: the package holds it, so the installer unpacks it in its sandbox and
moves it. The kill has to find the unpacked copy half written, and <plist> as it was.
"""

from __future__ import annotations

import glob
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

SANDBOXES = "/Library/InstallerSandboxes/.PKInstallSandboxManager/*/Root"
INSTALLERS = re.compile(r"/(pre|post)install( |$)|^/usr/sbin/installer( |$)|/(installd|package_script_service)( |$)")
PARTIAL = Path("/tmp/partial-files")

File = tuple[int, int]


def seen(path: str) -> File | None:
    """A file's inode and size."""
    try:
        found = os.stat(path)
    except FileNotFoundError:
        return None
    return found.st_ino, found.st_size


def large(plist: str, writer: str) -> dict[str, File]:
    """The new file, where it is on its way: no other one there has a megabyte."""
    folder = os.path.dirname(plist)
    found = {}
    for place in glob.glob(SANDBOXES + folder) if writer == "package" else [folder]:
        try:
            names = os.listdir(place)
        except FileNotFoundError:
            continue
        for name in names:
            path = os.path.join(place, name)
            file = seen(path) if path != plist else None
            if file and file[1] > 1_000_000:
                found[path] = file
    return found


def installation(name: str) -> set[int]:
    """The processes of the update and the installer, and their children."""
    # The updater too, as it would undo the update when its installer dies.
    updater = f"/usr/local/{name}/{name} update"
    listed = subprocess.run(["/bin/ps", "-axo", "pid=,ppid=,command="], capture_output=True, text=True, check=True).stdout
    processes = [line.split(None, 2) for line in listed.splitlines()]
    family = {int(pid) for pid, _, *command in processes if command and (INSTALLERS.search(command[0]) or f"{command[0]} ".startswith(f"{updater} "))}
    while more := {int(pid) for pid, parent, *_ in processes if int(parent) in family} - family:
        family |= more
    return family


def kill_installation(name: str) -> None:
    # The installer's services can start the package's script after a kill, so until none is left.
    end, quiet = time.monotonic() + 30, 0
    while quiet < 5:
        if time.monotonic() > end:
            sys.exit("the installation does not end")
        family = installation(name)
        for pid in family:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        quiet = 0 if family else quiet + 1
        time.sleep(0.1 if quiet else 0)


def watch(plist: str, writer: str, full: int, package: str) -> bool:
    before = seen(plist)
    seen_there: list[File | None] = []
    on_its_way: set[str] = set()
    installer = subprocess.Popen(["/usr/sbin/installer", "-pkg", package, "-target", "/"])
    while installer.poll() is None:
        now = seen(plist)
        if not seen_there or now != seen_there[-1]:
            seen_there.append(now)
        on_its_way |= set(large(plist, writer))
    seen_there.append(seen(plist))
    print("before:", before, "seen there:", seen_there, "on its way:", sorted(on_its_way), "full size:", full)
    whole = all(file and file[1] in (before and before[1], full) for file in seen_there)
    last = seen_there[-1]
    return installer.returncode == 0 and whole and last is not None and last[1] == full


def cut(plist: str, writer: str, full: int) -> bool:
    before, left = seen(plist), large(plist, writer)

    def on_its_way() -> dict[str, File]:
        return {path: file for path, file in large(plist, writer).items() if left.get(path) != file}

    end = time.monotonic() + 180
    while (now := seen(plist)) == before and not (found := on_its_way()):
        if time.monotonic() > end:
            print("the installation never wrote it")
            return False
    print("full size:", full, "before:", before, "seen first:", now if now != before else found)
    kill_installation(Path(plist).name.split(".")[1])
    after, found = seen(plist), on_its_way()
    PARTIAL.write_text("".join(f"{path}\n" for path in found))
    print("after the kill:", after, found)
    half = [path for path, (_, size) in found.items() if size < full] if after == before else []
    if after != before and writer == "script" and (after is None or after[1] < full):
        half = [plist]
    print("cut while half written:", *half or ["nothing"])
    return bool(half)


def main() -> int:
    what, writer, plist, new, *package = sys.argv[1:]
    full = Path(new).stat().st_size
    return 0 if (watch(plist, writer, full, *package) if what == "watch" else cut(plist, writer, full)) else 1


if __name__ == "__main__":
    sys.exit(main())
