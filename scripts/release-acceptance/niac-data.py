"""Where NIAC 0.161.0's Windows service keeps its files: names and sizes only."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import windows
from common import download, prepare_browser

TAG = "v0.161.0"
PROFILE = Path(os.environ["SystemRoot"]) / "System32/config/systemprofile"
PLACES = [PROFILE / ".niac", windows.DATA / "NiAC", Path.home() / ".niac"]


def listing(when: str) -> None:
    print(f"\n=== {when}", flush=True)
    for place in PLACES:
        print(f"--- {place}{'' if place.exists() else ': not there'}")
        for path in sorted(place.rglob("*")):
            if path.is_file():
                print(f"{path.stat().st_size:>10}  {path.relative_to(place)}")


def main() -> int:
    niac = next(p for p in windows.PRODUCTS if p.name == "niac")
    work = Path(tempfile.mkdtemp(prefix="niac-data-"))
    download(niac.repo, TAG, ["*-windows-amd64.msi"], work)
    package = next(work.glob("*.msi"))
    run = windows.Acceptance({"niac": (package, package)}, prepare_browser(work))
    listing("before the install")
    run.install(niac, package, "release")
    listing("after the install")
    run.set_up(niac)
    made = run.browser(niac, "scenario")
    print("scenario saved:", made["ok"], made.get("detail"), made.get("error", ""))
    token = subprocess.run([str(windows.PROGRAMS / niac.binary), "token", "create", "--name", "probe", "--scope", "read-only"], capture_output=True, check=False)
    print("niac token create exited", token.returncode)
    listing("after an account, a saved scenario and a token")
    environment = run.ps(f"(Get-ItemProperty 'HKLM:\\SYSTEM\\CurrentControlSet\\Services\\{niac.service}').Environment").stdout.strip()
    print("the service's own environment:", environment or "none")
    run.uninstall(niac, package, purge=True)
    listing("after an uninstall with PURGE=1")
    return 0


if __name__ == "__main__":
    sys.exit(main())
