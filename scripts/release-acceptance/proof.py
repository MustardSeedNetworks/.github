"""Proof for what NIAC keeps, on packages that CI built from main with the numbered backups (niac-go#3958).

    proof.py linux DISTRO niac kept|lost
    proof.py macos|windows niac kept|lost

0.165.0 and 0.166.0 are the same but for the name. 0.167.0 numbers captured profiles 2 without reading 1, so it loses them,
and numbers the state of a run 3 while it still reads 2: the run has to name the first and warn of the second.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import common
import saved_files

NAME = "niac"
raises = saved_files.raised
RAISED: list[str] = []
common.FIRST = saved_files.FIRST = "v0.165.0"
RUNS = dict(zip(("v0.165.0", "v0.166.0", "v0.167.0"), os.environ["BUILDS"].split(), strict=True))
WORK = Path(os.environ["RUNNER_TEMP"]) / "proof"


def fetch(tag: str, pattern: str) -> Path:
    into = WORK / tag
    if not into.exists():
        subprocess.run(["gh", "run", "download", RUNS[tag], "-R", "MustardSeedNetworks/niac-go", "-D", str(into)], check=True)
    return next(p for p in into.rglob(pattern) if tag[1:] in p.name)


def named(run: common.Report, details: list[tuple[str, str]], expected: dict[str, str]) -> bool:
    """Whether exactly these checks failed, each for the reason expected."""
    failed = {what: detail for what, detail in details}
    right = failed.keys() == expected.keys() and all(re.search(expected[what], failed[what]) for what in expected)
    print(f"\nPROOF {'OK' if right else 'WRONG'}: expected to fail {sorted(expected)}, failed: {json.dumps(failed, indent=1)}\n", flush=True)
    return right


def noting(before: dict[str, int], after: dict[str, int]) -> list[str]:
    found = raises(before, after)
    RAISED.extend(found)
    return found


def result(run: common.Report, details: list[tuple[str, str]], wanted: list[str], what: str, when: list[str], raised: bool) -> bool:
    missing = [name for name in wanted if not run.ran[name]]
    expected = {f"niac: {saved_files.kept(each)}": "^\\s*the profile: was K1, is None$" for each in when} if what == "lost" else {}
    print("checked:", len(run.ran), "did not run:", missing, "raised:", sorted(set(RAISED)), flush=True)
    good = named(run, details, expected)
    return good and not missing and set(RAISED) == ({"runtime: format 2, then 3"} if raised else set())


def watched(run: common.Report) -> list[tuple[str, str]]:
    details, check = [], run.check

    def noted(ok: bool, name: str, detail: str = "") -> bool:
        if not ok:
            details.append((name, detail))
        return check(ok, name, detail)

    run.check = noted
    return details


def linux(distro: str, _: str, what: str) -> bool:
    import linux as script

    product = [p for p in script.PRODUCTS if p.name == NAME]
    tags = {"kept": ("v0.165.0", "v0.166.0"), "lost": ("v0.166.0", "v0.167.0", "v0.165.0")}[what]
    packages, browser = WORK / "packages", WORK / "browser"
    browser.mkdir(parents=True)
    for tag in tags:
        folder = packages / NAME / tag / distro
        folder.mkdir(parents=True)
        # Without niac-content: a dry run names it by its commit, so one can sort below the one it follows.
        shutil.copy(fetch(tag, {"ubuntu": "niac_*_amd64.deb", "fedora": "niac-0*.x86_64.rpm"}[distro]), folder)
    subprocess.run(["podman", "build", "-q", "-t", script.BROWSER_IMAGE, "-"], check=True, text=True, input=script.BROWSER_CONTAINERFILE)
    for name in script.BROWSER_FILES:
        shutil.copy(script.HERE / name, browser)
    subprocess.run(["podman", "run", "--rm", "-v", f"{browser}:/work:Z", "-w", "/work", script.BROWSER_IMAGE, "npm", "ci", "--silent"], check=True)
    run = script.Acceptance(distro, product, packages, {NAME: tags}, browser, set())
    details = watched(run)
    run.upgrade()
    for start in range(2, len(tags)):
        run.upgrade(start)
    run.stop()
    print(json.dumps(run.formats[NAME], indent=1), flush=True)
    if len(tags) > 2:
        saved_files.check_listed(run.check, NAME, NAME, tags[0], run.formats[NAME], tags[2])
    versions = {NAME: (*tags, tags[0]) if len(tags) == 2 else tags}  # the script always has a third version, the proof does not
    wanted = [name for name in script.required(distro, product, versions, False)
              if re.search(r"the upgrade from|a backup" + "|format-releases" * (len(tags) > 2), name) and "scenario" not in name]
    olds = [tag[1:] for tag in (tags[0], *tags[2:])]
    when = [each for old in ("v" + o for o in olds) for each in (f"after the upgrade from {old}", saved_files.restored(old))]
    return result(run, details, wanted, what, [*when, "after its page restored a backup"], what == "lost")


INSTALLED = r"""(Get-ItemProperty HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\* |
    Where-Object DisplayName -like '*NIAC*').DisplayVersion"""


def installed_version(run: common.Report) -> None:
    """The Windows program of a dry run calls itself by its branch. What Windows lists as installed names the package."""
    check = run.check

    def by_package(ok: bool, name: str, detail: str = "") -> bool:
        if not ok and name.endswith(" runs 0.166.0") and detail == "proof/numbered-builds runs":
            detail = run.ps(INSTALLED).stdout.strip()
            print(f"Windows lists the installed package as {detail}", flush=True)
            ok = re.fullmatch(r"0\.166\.0(\.0)?", detail) is not None
        return check(ok, name, detail)

    run.check = by_package


def desktop(system: str, _: str, what: str) -> bool:
    script = __import__(system)
    product = [p for p in script.PRODUCTS if p.name == NAME]
    pattern = {"macos": "*-darwin-arm64.pkg", "windows": "*-windows-amd64.msi"}[system]
    tags = {"kept": ("v0.165.0", "v0.166.0"), "lost": ("v0.166.0", "v0.167.0")}[what]
    packages = {NAME: tuple(fetch(tag, pattern) for tag in tags)}
    run = script.Acceptance(packages, common.prepare_browser(WORK))
    if system == "windows":
        installed_version(run)
    details = watched(run)
    if system == "macos":
        run.trust_a_stand_in()
    run.upgrade(product)
    names = script.required(product, run.versions, True) if system == "macos" else script.required(product, run.versions, set(), True)
    wanted = [name for name in names if re.search("the upgrade from|a backup|its data|after a restore", name) and "uninstall keeps" not in name and "by hand" not in name]
    when = ["after the upgrade from 0.166.0", saved_files.restored("0.166.0")]
    return result(run, details, wanted, what, when, False)


saved_files.raised = noting


if __name__ == "__main__":
    sys.exit(0 if (linux(*sys.argv[2:]) if sys.argv[1] == "linux" else desktop(*sys.argv[1:])) else 1)
