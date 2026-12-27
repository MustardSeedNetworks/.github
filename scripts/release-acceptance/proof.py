"""Proof for what Trellis keeps, on packages that CI built, and that Stem's program still works after the move.

    proof.py linux DISTRO stem|trellis kept|lost|same|unsaid
    proof.py macos|windows stem|trellis kept|lost

same: the restore is on the same computer, so the license has to be missed. unsaid: 0.60.0 does not have the sentence yet.

Trellis's builds are named 0.37.0 to 0.40.0. 0.37.0 stands for the first release that everything updates from. 0.39.0 adds a
column to its database, and 0.40.0 forgets the combined maps: the run has to name those, and nothing else.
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

NAME = "stem" if "stem" in sys.argv else "trellis"
common.FIRST = saved_files.FIRST = {"stem": "v0.58.0", "trellis": "v0.37.0"}[NAME]
RUNS = dict(zip(("v0.58.0", "v0.59.0", "v0.60.0", "v0.61.0", "v0.62.0", "v0.63.0", "v0.37.0", "v0.38.0", "v0.39.0", "v0.40.0"), os.environ["BUILDS"].split(), strict=True))
WORK = Path(os.environ["RUNNER_TEMP"]) / "proof"


def fetch(tag: str, pattern: str) -> Path:
    into = WORK / tag
    if not into.exists():
        subprocess.run(["gh", "run", "download", RUNS[tag], "-R", f"MustardSeedNetworks/{NAME}", "-D", str(into)], check=True)
    return next(p for p in into.rglob(pattern) if tag[1:] in p.name)


def named(run: common.Report, details: list[tuple[str, str]], expected: dict[str, str]) -> bool:
    """Whether exactly these checks failed, each for the reason expected."""
    failed = {what: detail for what, detail in details}
    right = failed.keys() == expected.keys() and all(re.search(expected[what], failed[what]) for what in expected)
    print(f"\nPROOF {'OK' if right else 'WRONG'}: expected to fail {sorted(expected)}, failed: {json.dumps(failed, indent=1)}\n", flush=True)
    return right


def linux(distro: str, _: str, what: str) -> bool:
    import linux as script

    product = [p for p in script.PRODUCTS if p.name == NAME]
    tags = {"stem kept": ("v0.59.0", "v0.63.0", "v0.58.0"), "stem same": ("v0.59.0", "v0.63.0", "v0.58.0"), "stem unsaid": ("v0.59.0", "v0.60.0", "v0.58.0"), "stem lost": ("v0.61.0", "v0.62.0", "v0.60.0", "v0.58.0"),
            "trellis kept": ("v0.38.0", "v0.39.0", "v0.37.0"), "trellis lost": ("v0.39.0", "v0.40.0", "v0.38.0", "v0.37.0")}[f"{NAME} {what}"]
    packages, browser = WORK / "packages", WORK / "browser"
    browser.mkdir(parents=True)
    for tag in tags:
        folder = packages / NAME / tag / distro
        folder.mkdir(parents=True)
        shutil.copy(fetch(tag, {"ubuntu": "*_amd64.deb", "fedora": "*.x86_64.rpm"}[distro]), folder)
    subprocess.run(["podman", "build", "-q", "-t", script.BROWSER_IMAGE, "-"], check=True, text=True, input=script.BROWSER_CONTAINERFILE)
    for name in script.BROWSER_FILES:
        shutil.copy(script.HERE / name, browser)
    subprocess.run(["podman", "run", "--rm", "-v", f"{browser}:/work:Z", "-w", "/work", script.BROWSER_IMAGE, "npm", "ci", "--silent"], check=True)
    run = script.Acceptance(distro, product, packages, {NAME: tags}, browser, set())
    if what == "same":
        run.become = lambda machine: machine
    details, check = [], run.check

    def noted(ok: bool, name: str, detail: str = "") -> bool:
        if not ok:
            details.append((name, detail))
        return check(ok, name, detail)

    run.check = noted
    run.upgrade()
    for start in range(2, len(tags)):
        run.upgrade(start)
    run.stop()
    previous, new, older, *_ = tags
    formats = run.formats[NAME]
    print(json.dumps(formats, indent=1), flush=True)
    saved_files.check_listed(run.check, NAME, NAME, previous, formats, older)
    wanted = [name for name in script.required(distro, product, run.versions, False) if re.search(r"the upgrade from|format-releases|a backup", name)]
    missing = [name for name in wanted if not run.ran[name]]
    print("did not run:", missing, flush=True)
    lost = {"trellis": "the combined map: was .*, is None", "stem": "the campaign: was .*, is None"}[NAME]
    file = {"trellis": "surveys.db: format 10, then 11", "stem": "campaigns: format 1, then 2"}[NAME]
    # Stem's 0.61.0 already writes what 0.62.0 reads.
    from_ = {"trellis": ("v0.39.0", "v0.38.0", "v0.37.0"), "stem": ("v0.60.0", "v0.58.0")}[NAME]
    unsaid = {f"stem: {saved_files.names_license(old)}": "State restored from" for old in ("v0.59.0", "v0.58.0")}
    expected = unsaid if what == "unsaid" else unsaid | {f"stem: {saved_files.kept(saved_files.restored(old))}": "the trial: was wrong_device, is 20" for old in ("v0.59.0", "v0.58.0")} if what == "same" else {} if what != "lost" else {
        **{f"{NAME}: {saved_files.kept(when)}": lost for old in from_ for when in (f"after the upgrade from {old}", saved_files.restored(old))},
        f"{NAME}: {previous} is in format-releases.txt if it changed the format of a file": file}
    good = named(run, details, expected) and not missing and all(run.ran[name] for name in expected)
    if what == "lost":
        with common.CHANGED_A_FORMAT.open("a", encoding="utf-8") as page:
            print(f"{NAME} {previous}", file=page)
        found = []
        saved_files.check_listed(lambda ok, name, detail: found.append(ok), NAME, NAME, previous, formats, older)
        print("PROOF with that release in the list:", found, flush=True)
        good &= found == [True]
    return good


def desktop(system: str, _: str, what: str) -> bool:
    script = __import__(system)
    product = [p for p in script.PRODUCTS if p.name == NAME]
    pattern = {"macos": "*-darwin-arm64.pkg", "windows": "*-windows-amd64.msi"}[system]
    tags = {"stem kept": ("v0.59.0", "v0.60.0"), "trellis kept": ("v0.38.0", "v0.39.0"), "trellis lost": ("v0.39.0", "v0.40.0")}[f"{NAME} {what}"]
    packages = {NAME: tuple(fetch(tag, pattern) for tag in tags)}
    run = script.Acceptance(packages, common.prepare_browser(WORK))
    details, check = [], run.check

    def noted(ok: bool, name: str, detail: str = "") -> bool:
        if not ok:
            details.append((name, detail))
        return check(ok, name, detail)

    run.check = noted
    if system == "macos":
        run.trust_a_stand_in()
    run.upgrade(product)
    names = script.required(product, run.versions, True) if system == "macos" else script.required(product, run.versions, set(), True)
    wanted = [name for name in names if re.search("the upgrade from|a backup|its data|after a restore", name) and "uninstall keeps" not in name and "by hand" not in name]
    missing = [name for name in wanted if not run.ran[name]]
    print("did not run:", missing, flush=True)
    expected = {} if what == "kept" else {f"trellis: {saved_files.kept(when)}": "the combined map: was .*, is None"
                                          for when in ("after the upgrade from 0.39.0", saved_files.restored("0.39.0"))}
    return named(run, details, expected) and not missing and saved_files.NONE_LEFT in " ".join(run.ran)


if __name__ == "__main__":
    sys.exit(0 if (linux(*sys.argv[2:]) if sys.argv[1] == "linux" else desktop(*sys.argv[1:])) else 1)
