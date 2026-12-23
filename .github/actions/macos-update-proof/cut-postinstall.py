#!/usr/bin/env python3
"""cut-postinstall.py cut|watch script|package <plist> <new file>

cut: kill a package's installation while it writes <plist>. The new file is so
large that writing it takes a while. Fails if the kill came before or after that.

watch: let the installation go on, and fail if <plist> is ever missing or neither
the old file nor all of the new one.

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
# The updater too, as it would undo the update when its installer dies.
INSTALLERS = re.compile(r"/(pre|post)install( |$)|^/usr/sbin/installer( |$)|/(installd|package_script_service)( |$)|^/usr/local/\w+/\w+ update( |$)")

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


def installation() -> set[int]:
    """The processes of the update and the installer, and their children."""
    listed = subprocess.run(["/bin/ps", "-axo", "pid=,ppid=,command="], capture_output=True, text=True, check=True).stdout
    processes = [line.split(None, 2) for line in listed.splitlines()]
    family = {int(pid) for pid, _, *command in processes if command and INSTALLERS.search(command[0])}
    while more := {int(pid) for pid, parent, *_ in processes if int(parent) in family} - family:
        family |= more
    return family


def kill_installation() -> None:
    # The installer's services can start the package's script after a kill, so until none is left.
    end, quiet = time.monotonic() + 30, 0
    while quiet < 5:
        if time.monotonic() > end:
            sys.exit("the installation does not end")
        family = installation()
        for pid in family:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        quiet = 0 if family else quiet + 1
        time.sleep(0.1 if quiet else 0)


def main() -> int:
    what, writer, plist, new = sys.argv[1:]
    full = Path(new).stat().st_size
    before, left = seen(plist), large(plist, writer)
    on_its_way: dict[str, File] = {}
    end = time.monotonic() + 180
    while (now := seen(plist)) == before:
        beside = {path: file for path, file in large(plist, writer).items() if left.get(path) != file}
        on_its_way |= beside
        if beside and what == "cut":
            break
        if time.monotonic() > end:
            print("the installation never wrote it")
            return 1
    if what == "watch":
        print("before:", before, "on its way:", on_its_way, "then:", now)
        return 0 if now and now[1] == full else 1

    kill_installation()
    after, beside = seen(plist), {path: file for path, file in large(plist, writer).items() if left.get(path) != file}
    print("full size:", full, "before:", before, "seen first:", now if now != before else on_its_way)
    print("after the kill:", after, beside)
    if after != before:
        half = writer == "script" and (after is None or after[1] < full)
    else:
        half = any(size < full for _, size in beside.values())
    if not half:
        print("the cut came before or after the write")
    return 0 if half else 1


if __name__ == "__main__":
    sys.exit(main())
