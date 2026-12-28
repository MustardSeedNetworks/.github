"""Proof that the restore lines run in this form: Stem and Trellis on Linux, nothing left out on purpose.

    proof.py ubuntu|fedora stem|trellis

Trellis comes from the published 0.36.0 and from a build named 0.37.0, to one named 0.38.0. Stem comes from a build named 0.59.0 and
from the unsigned dry run of main that 0.58.0 is made from, to one named 0.63.0.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import common
import linux as script
import saved_files

DISTRO, NAME = sys.argv[1:]
common.FIRST = saved_files.FIRST = {"stem": "v0.58.0", "trellis": "v0.36.0"}[NAME]
TAGS = {"stem": ("v0.59.0", "v0.63.0", "v0.58.0"), "trellis": ("v0.36.0", "v0.38.0", "v0.37.0")}[NAME]
RUNS = {"v0.59.0": "52090121220", "v0.63.0": "52135385267", "v0.58.0": "52239138929", "v0.37.0": "52125731972", "v0.38.0": "52125848452"}
WORK = Path(os.environ["RUNNER_TEMP"]) / "proof"
PATTERN = {"ubuntu": "*_amd64.deb", "fedora": "*.x86_64.rpm"}[DISTRO]


def fetch(tag: str) -> Path:
    into = WORK / tag
    if tag in RUNS:
        subprocess.run(["gh", "run", "download", RUNS[tag], "-R", f"MustardSeedNetworks/{NAME}", "-D", str(into)], check=True)
    else:
        subprocess.run(["gh", "release", "download", tag, "-R", f"MustardSeedNetworks/{NAME}", "-D", str(into), "-p", PATTERN], check=True)
    found, = into.rglob(PATTERN)
    print(tag, "is", found.name, flush=True)
    return found


packages, browser = WORK / "packages", WORK / "browser"
browser.mkdir(parents=True)
for tag in TAGS:
    folder = packages / NAME / tag / DISTRO
    folder.mkdir(parents=True)
    shutil.copy(fetch(tag), folder)
subprocess.run(["podman", "build", "-q", "-t", script.BROWSER_IMAGE, "-"], check=True, text=True, input=script.BROWSER_CONTAINERFILE)
for name in script.BROWSER_FILES:
    shutil.copy(script.HERE / name, browser)
subprocess.run(["podman", "run", "--rm", "-v", f"{browser}:/work:Z", "-w", "/work", script.BROWSER_IMAGE, "npm", "ci", "--silent"], check=True)
product = [p for p in script.PRODUCTS if p.name == NAME]
run = script.Acceptance(DISTRO, product, packages, {NAME: TAGS}, browser, set())
failed, check = {}, run.check


def noted(ok: bool, name: str, detail: str = "") -> bool:
    if not ok:
        failed[name] = detail
    return check(ok, name, detail)


run.check = noted
run.upgrade()
run.upgrade(2)
run.stop()
print(json.dumps(run.formats[NAME], indent=1), flush=True)
wanted = [name for name in script.required(DISTRO, product, run.versions, False) if re.search(r"the upgrade from|a backup|whose license", name)]
missing = [name for name in wanted if not run.ran[name]]
restores = [name for name in wanted if "restore" in name]
print(f"\nPROOF {'WRONG' if failed or missing or not restores else 'OK'}: failed {json.dumps(failed, indent=1)}, did not run {missing}, restores {json.dumps(restores, indent=1)}", flush=True)
sys.exit(bool(failed or missing or not restores))
