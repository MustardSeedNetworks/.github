#!/usr/bin/env python3
"""List the software by others that is built into a product, with its licenses.

    ./scripts/shared-check.sh built-in-licenses -- write
    ./scripts/shared-check.sh built-in-licenses -- check dist/seed-linux/seed ...

`write` runs between the page's build and the program's. It makes one text file
from what goes in: the Go modules whose packages each system's program compiles,
Go itself, the npm packages and fonts in the page's bundle, and the parts that
no tool can see (C libraries and data), which the product names by hand.

`check` looks at the finished programs. It is red when a program holds a module
or a Go version that the file does not name for its system, when the file names
one that is not in it, when a C library's mark is missing, and when the file
itself is not inside.

Both are red for anything without a license text. The product's
scripts/built-in-software.toml:

    product = "Seed"
    package = "./cmd/seed"
    page = "internal/api/ui"              # where the page's build goes
    node_modules = "ui/node_modules"
    list = "internal/api/ui/licenses.txt"

    [[system]]
    name = "Linux"
    goos = "linux"
    goarch = ["amd64", "arm64"]
    cgo = true

    [[part]]                              # C code and data, by hand
    name = "libpcap"
    version = "1.10.6"
    systems = ["Linux"]
    text = "scripts/licenses/libpcap.txt"
    mark = "libpcap version 1.10.6"       # what only this part puts in a program

    [[part]]                              # a program that is packed beside it
    name = "iperf3"
    version = "3.22.2"
    systems = ["Linux"]
    in = "beside"                         # or "page"; without it, the program
    text = "scripts/licenses/iperf3.txt"
    note = "Only in the .tar.gz download."

    [[part]]                              # data whose source names no license
    name = "List of manufacturers"
    note = "From the public listing at example.org, which names no license."

    [texts]                               # for a package that ships no text
    "some-npm-package" = "scripts/licenses/some-npm-package.txt"

Vite writes the page's packages with `build.license: { fileName:
'.vite/license.json' }`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import textwrap
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

CONFIG = Path("scripts/built-in-software.toml")
GORELEASER = Path(".goreleaser.yml")
OWN = ("github.com/MustardSeedNetworks/", "@mustardseednetworks/")
TEXT_FILE = re.compile(r"(licen[cs]e|copying|copyright|notice|patents|unlicense)", re.IGNORECASE)
# A license for a module's logo or its documentation, neither of which is built in.
NOT_CODE = re.compile(r"(\.docs|-logo|\.go)$", re.IGNORECASE)
PAGE_CODE = {".js", ".css", ".html", ".json", ".map", ".webmanifest", ".txt", ".gz", ".br"}
# Tailwind and others leave this in a style sheet, which Vite's list does not cover.
STYLE_BANNER = re.compile(r"/\*!\s*(@?[\w./-]+)\s+v(\d[\w.+-]*)")
STATIC_LIBRARY = re.compile(r"\blib([\w+-]+)\.a\b")
PROGRAM, PAGE, BESIDE = "In the program", "On the pages", "Beside the program"
PLACES = {"program": PROGRAM, "page": PAGE, "beside": BESIDE}


class Problem(Exception):
    """What is wrong and what to do about it, one line each."""


@dataclass
class Item:
    section: str
    name: str
    version: str
    systems: set[str] = field(default_factory=set)
    texts: list[str] = field(default_factory=list)
    note: str = ""

    @property
    def label(self) -> str:
        return f"{self.name} {self.version}".strip()


@dataclass(frozen=True)
class System:
    name: str
    goos: str
    goarch: tuple[str, ...]
    cgo: bool


class Product:
    def __init__(self) -> None:
        if not CONFIG.is_file():
            raise Problem(f"{CONFIG} is missing. It names the product's program, page and hand-kept parts.")
        self.raw = tomllib.loads(CONFIG.read_text(encoding="utf-8"))
        self.name: str = self.raw["product"]
        self.list = Path(self.raw["list"])
        self.systems = [System(s["name"], s["goos"], tuple(s["goarch"]), s["cgo"]) for s in self.raw["system"]]
        self.parts: list[dict] = self.raw.get("part", [])
        self.texts: dict[str, str] = self.raw.get("texts", {})
        names = {s.name for s in self.systems}
        for part in self.parts:
            if not part.get("text") and not part.get("note"):
                raise Problem(f"{CONFIG}: {part['name']} needs a text, or a note that says where it is from")
            if part.get("in", "program") not in PLACES:
                raise Problem(f"{CONFIG}: {part['name']} is in \"{part['in']}\", which is none of {', '.join(PLACES)}")
            if unknown := set(part.get("systems", names)) - names:
                raise Problem(f"{CONFIG}: {part['name']} names an unknown system: {', '.join(sorted(unknown))}")

    def part_systems(self, part: dict) -> set[str]:
        return set(part.get("systems", [s.name for s in self.systems]))


def run(*command: str, env: dict[str, str] | None = None) -> str:
    done = subprocess.run(command, capture_output=True, text=True, env=env, check=False)
    if done.returncode:
        raise Problem(f"`{' '.join(command)}` failed:\n{done.stderr.strip()}")
    return done.stdout


def read_text(path: Path) -> str:
    text = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    return "\n".join(line.rstrip() for line in text.splitlines()).strip("\n")


def texts_in(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir() if p.is_file() and TEXT_FILE.match(p.name) and not NOT_CODE.search(p.name))


# --- the program -------------------------------------------------------------


def packages(product: Product, system: System, goarch: str) -> Iterator[dict]:
    env = dict(os.environ, GOOS=system.goos, GOARCH=goarch, CGO_ENABLED="1" if system.cgo else "0")
    out = run("go", "list", "-deps", "-json=ImportPath,Dir,Module", product.raw["package"], env=env)
    decoder, at = json.JSONDecoder(), 0
    while at < len(out):
        if out[at].isspace():
            at += 1
            continue
        package, at = decoder.raw_decode(out, at)
        yield package


def module_texts(package: Path, module: Path) -> set[Path]:
    """The texts beside a package and in every folder above it, up to its module."""
    found: set[Path] = set()
    for folder in [package, *package.parents]:
        found.update(texts_in(folder))
        if folder == module:
            return found
    raise Problem(f"{package} is not inside its module {module}")


def go_modules(product: Product) -> list[Item]:
    items: dict[tuple[str, str], Item] = {}
    files: dict[tuple[str, str], tuple[Path, set[Path]]] = {}
    for system in product.systems:
        for goarch in system.goarch:
            for package in packages(product, system, goarch):
                module = package.get("Module")
                if not module or module.get("Main"):
                    continue
                module = module.get("Replace") or module
                if module["Path"].startswith(OWN):
                    continue
                key = (module["Path"], module.get("Version", ""))
                items.setdefault(key, Item(PROGRAM, *key)).systems.add(system.name)
                folder = Path(module["Dir"])
                files.setdefault(key, (folder, set()))[1].update(module_texts(Path(package["Dir"]), folder))
    for key, (folder, found) in files.items():
        # The module's own text first, then those of the parts it took in.
        ordered = sorted(found, key=lambda p: (len(p.relative_to(folder).parts), p.as_posix()))
        items[key].texts = [read_text(p) for p in ordered]
    return list(items.values())


def go_itself(product: Product) -> Item:
    root = Path(run("go", "env", "GOROOT").strip())
    version = run("go", "env", "GOVERSION").split()[0].removeprefix("go")
    # Homebrew keeps LICENSE beside GOROOT instead of in it.
    license_file = next((p for p in (root / "LICENSE", root.parent / "LICENSE") if p.is_file()), None)
    if license_file is None:
        raise Problem(f"Go's own LICENSE is not in {root}")
    files = dict.fromkeys([license_file, *texts_in(root)])
    return Item(PROGRAM, "Go", version, {s.name for s in product.systems}, [read_text(p) for p in files])


def hand_kept(product: Product) -> list[Item]:
    libraries = set(STATIC_LIBRARY.findall(GORELEASER.read_text(encoding="utf-8"))) if GORELEASER.is_file() else set()
    if missing := libraries - {part["name"].removeprefix("lib") for part in product.parts}:
        raise Problem(
            f"{GORELEASER} links lib{sorted(missing)[0]}.a into the program, and {CONFIG} has no [[part]] for it."
        )
    return [
        Item(
            PLACES[part.get("in", "program")],
            part["name"],
            part.get("version", ""),
            product.part_systems(part),
            [read_text(Path(part["text"]))] if part.get("text") else [],
            part.get("note", ""),
        )
        for part in product.parts
    ]


# --- the page ----------------------------------------------------------------


def npm_folder(node_modules: Path, name: str, version: str) -> Path:
    for folder in [node_modules / name, *node_modules.glob(f"**/node_modules/{name}")]:
        manifest = folder / "package.json"
        if manifest.is_file() and json.loads(manifest.read_text(encoding="utf-8")).get("version") == version:
            return folder
    raise Problem(f"{name} {version} is in the page, but not in {node_modules}. Build the page again after `npm ci`.")


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def package_of(file: Path) -> tuple[str, str]:
    for folder in file.parents:
        manifest = folder / "package.json"
        if manifest.is_file():
            data = json.loads(manifest.read_text(encoding="utf-8"))
            if "name" in data and "version" in data:
                return data["name"], data["version"]
    raise Problem(f"no package holds {file}")


def asset_packages(page: Path, node_modules: Path) -> set[tuple[str, str]]:
    """The packages that the page's fonts and pictures come from, told by their content.

    One that is no package's is the product's own, if the product's source has it.
    """
    wanted: dict[str, Path] = {}
    sizes: set[int] = set()
    for file in page.rglob("*"):
        if file.is_file() and not file.name.startswith(".") and file.suffix not in PAGE_CODE:
            wanted[digest(file)] = file
            sizes.add(file.stat().st_size)
    suffixes = {file.suffix for file in wanted.values()}
    found: set[tuple[str, str]] = set()

    def match(root: Path, *, own: bool) -> None:
        for folder, folders, names in os.walk(root):
            if own:
                folders[:] = [name for name in folders if name != "node_modules"]
            for name in names:
                file = Path(folder, name)
                if file.suffix not in suffixes or file.stat().st_size not in sizes:
                    continue
                if wanted.pop(digest(file), None) and not own:
                    found.add(package_of(file))

    match(node_modules.parent, own=True)
    match(node_modules.resolve(), own=False)
    if wanted:
        names = ", ".join(sorted(file.name for file in wanted.values()))
        raise Problem(f"the page holds files that no package and no source folder has: {names}")
    return found


def page_items(product: Product) -> list[Item]:
    page, node_modules = Path(product.raw["page"]), Path(product.raw["node_modules"])
    listed = page / ".vite/license.json"
    if not listed.is_file():
        raise Problem(f"{listed} is missing. Build the page first, with `build.license` set in Vite's config.")
    found = {(entry["name"], entry["version"]) for entry in json.loads(listed.read_text(encoding="utf-8"))}
    for style in page.rglob("*.css"):
        found.update(STYLE_BANNER.findall(style.read_text(encoding="utf-8")))
    found |= asset_packages(page, node_modules)

    items = []
    for name, version in sorted(found):
        if name.startswith(OWN):
            continue
        texts = [read_text(p) for p in texts_in(npm_folder(node_modules, name, version))]
        if not texts and name in product.texts:
            texts = [read_text(Path(product.texts[name]))]
        items.append(Item(PAGE, name, version, {s.name for s in product.systems}, texts))
    return items


# --- the list ----------------------------------------------------------------


def render(product: Product, items: list[Item]) -> str:
    everywhere = [s.name for s in product.systems]
    numbers: dict[str, int] = {}
    holders: dict[str, list[str]] = {}
    lines = [
        f"Software built into {product.name}",
        "",
        "This file names the software by others that is built into this product, with the",
        "licenses and notices it comes with. The numbers lead to the texts below. Where no",
        f"system is named, the software is in {product.name} for {', '.join(everywhere[:-1])} and {everywhere[-1]}.",
        "",
        f"{product.name} itself is made by Mustard Seed Networks and has a license of its own.",
    ]
    for section in PLACES.values():
        chosen = sorted((i for i in items if i.section == section), key=lambda i: (i.name.lower(), i.version))
        if not chosen:
            continue
        lines += ["", "", section, ""]
        for item in chosen:
            refs = []
            for text in item.texts:
                key = " ".join(text.split())
                if key not in numbers:
                    numbers[key] = len(numbers) + 1
                    holders[key] = [text]
                holders[key].append(item.label)
                refs.append(numbers[key])
            only = "" if item.systems == set(everywhere) else f" ({', '.join(s for s in everywhere if s in item.systems)})"
            lines.append(f"  {item.label}{only}  {' '.join(f'[{n}]' for n in dict.fromkeys(refs))}".rstrip())
            if item.note:
                lines += textwrap.wrap(item.note, 80, initial_indent="      ", subsequent_indent="      ")
    for key, number in numbers.items():
        text, *names = holders[key]
        lines += ["", "", "=" * 80, f"[{number}] {', '.join(dict.fromkeys(names))}", "=" * 80, "", text]
    return "\n".join(lines) + "\n"


LINE = re.compile(r"^  (?P<label>\S.*?)(?: \((?P<systems>[^)]*)\))?  \[\d")


def listed(text: str, system: str) -> set[str]:
    """What the file names for a system's program, each with its version."""
    found, section = set(), ""
    for line in text.splitlines():
        if line.startswith("===="):
            break
        if line in PLACES.values():
            section = line
        elif section == PROGRAM and (match := LINE.match(line)):
            if match["systems"] is None or system in match["systems"].split(", "):
                found.add(match["label"])
    return found


def write(product: Product) -> None:
    items = [go_itself(product), *go_modules(product), *hand_kept(product), *page_items(product)]
    if without := [item.label for item in items if not any(item.texts) and not item.note]:
        raise Problem(
            "no license text for: " + ", ".join(sorted(without)) + ".\n"
            f"Read the license at its source and add the text to {CONFIG}, or do without the package."
        )
    product.list.write_text(render(product, items), encoding="utf-8")
    # Everything beside the page is built into the program, and this was only for the list.
    Path(product.raw["page"], ".vite/license.json").unlink()
    print(f"{product.list}: {len(items)} entries")


# --- the finished programs ---------------------------------------------------


def built_from(program: Path) -> tuple[str, bool, set[str]]:
    """A program's system, whether it has C code, and its modules and Go version."""
    first, *rest = run("go", "version", "-m", str(program)).splitlines()
    found, settings, last = {"Go " + first.split()[-1].removeprefix("go")}, {}, ""
    for line in rest:
        kind, *values = line.strip().split("\t")
        if kind == "dep":
            last = f"{values[0]} {values[1]}"
            found.add(last)
        elif kind == "=>":
            found.discard(last)
            found.add(f"{values[0]} {values[1]}")
        elif kind == "build":
            key, _, value = values[0].partition("=")
            settings[key] = value
    if "GOOS" not in settings:
        raise Problem(f"{program} does not say what it was built from")
    own = {entry for entry in found if entry.startswith(OWN)}
    return settings["GOOS"], settings.get("CGO_ENABLED") == "1", found - own


def check_program(product: Product, text: str, program: Path) -> list[str]:
    goos, cgo, inside = built_from(program)
    system = next((s for s in product.systems if s.goos == goos), None)
    if system is None:
        return [f"{program} is for {goos}, which {CONFIG} does not name"]
    problems = []
    if cgo != system.cgo:
        problems.append(f"{program} was built {'with' if cgo else 'without'} C code, and {CONFIG} says otherwise")
    named = listed(text, system.name) - {f"{part['name']} {part.get('version', '')}".strip() for part in product.parts}
    problems += [f"{program} holds {entry}, which is not in the list" for entry in sorted(inside - named)]
    problems += [f"the list names {entry}, which is not in {program}" for entry in sorted(named - inside)]
    content = program.read_bytes()
    for part in product.parts:
        if "mark" not in part:
            continue
        there, wanted = part["mark"].encode() in content, system.name in product.part_systems(part)
        if there != wanted:
            problems.append(f"{part['name']} is {'' if there else 'not '}in {program}, and {CONFIG} says otherwise")
    if text.encode() not in content:
        problems.append(f"{program} does not hold {product.list}. Write the list before the program is built.")
    return problems


def check(product: Product, programs: list[Path]) -> None:
    if not product.list.is_file():
        raise Problem(f"{product.list} is missing. Write it first.")
    text = product.list.read_text(encoding="utf-8")
    seen = {built_from(program)[0] for program in programs}
    problems = [f"no program for {s.name} was given" for s in product.systems if s.goos not in seen]
    for program in programs:
        problems += check_program(product, text, program)
    if problems:
        raise Problem("\n".join(problems))
    print(f"{product.list} matches {len(programs)} programs")


def main() -> int:
    parser = argparse.ArgumentParser(description="The licenses of the software built into a product.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("write", help="make the list, after the page's build and before the program's")
    commands.add_parser("check", help="compare it with the finished programs").add_argument(
        "programs", nargs="+", type=Path
    )
    args = parser.parse_args()
    try:
        product = Product()
        if args.command == "write":
            write(product)
        else:
            check(product, args.programs)
    except Problem as problem:
        for line in str(problem).splitlines():
            print(f"::error::{line}" if os.environ.get("GITHUB_ACTIONS") else line, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
