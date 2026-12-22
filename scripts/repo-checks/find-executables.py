#!/usr/bin/env python3
"""List the compiled executables git tracks in the current directory."""

from __future__ import annotations

import subprocess
from pathlib import Path

ELF_AND_MACH_O = (
    b"\x7fELF",
    b"\xfe\xed\xfa\xce",
    b"\xfe\xed\xfa\xcf",
    b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
)


def is_executable(path: Path) -> bool:
    with path.open("rb") as f:
        head = f.read(64)
    # "MZ" alone could open a text file; a Windows program's header has NULs.
    return head.startswith(ELF_AND_MACH_O) or (head.startswith(b"MZ") and b"\0" in head)


tracked = subprocess.run(["git", "ls-files", "-z"], check=True, capture_output=True, text=True)
for name in filter(None, tracked.stdout.split("\0")):
    path = Path(name)
    if path.is_file() and not path.is_symlink() and is_executable(path):
        print(f"  {name} ({path.stat().st_size:,} bytes)")
