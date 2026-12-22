#!/usr/bin/env python3
"""Every npm package a repo declares is used, and every one it imports is declared.

An unused package still ships its CVEs, Renovate PRs and install time. An
undeclared one works only while something else happens to install it, at
whatever version that wants. This replaces the products' weekly depcheck run,
which wrote both to a job summary and never failed.

A declared package counts as used when tracked source or config names it, when
a script runs one of its binaries, or when another declared package needs it
as a peer. `@types/x` counts when `x` is declared or imported. An import is
undeclared only when the lockfile installs that package, so tsconfig path
aliases are never mistaken for one.

Run from the repository root: scripts/shared-check.sh npm-deps
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

SOURCE = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".css")
CONFIG = (".json", ".jsonc", ".yml", ".yaml", ".html", ".sh", ".mk", ".toml", ".py")
CONFIG_NAMES = ("Makefile", "Dockerfile", ".npmrc")
SPECIFIER = re.compile(
    r"""(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire\s*\(\s*|@import\s+|@plugin\s+)['"]([^'"\n]+)['"]"""
)
COMMENT = re.compile(r"/\*.*?\*/|^\s*//[^\n]*", re.DOTALL | re.MULTILINE)


def tracked() -> list[Path]:
    # --others sees a new file before it is staged.
    out = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True, text=True, check=True,
    ).stdout
    paths = [Path(name) for name in out.split("\0") if name]
    return [p for p in paths if "node_modules" not in p.parts and "vendor" not in p.parts and p.is_file()]


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def package_of(specifier: str) -> str:
    parts = specifier.split("/")
    return "/".join(parts[:2]) if specifier.startswith("@") else parts[0]


def runtime_name(types_package: str) -> str:
    name = types_package.removeprefix("@types/")
    return "@" + name.replace("__", "/", 1) if "__" in name else name


def names(text: str, package: str) -> bool:
    """The package, or a path inside it, as a whole word."""
    return re.search(rf"(?<![\w@/.-]){re.escape(package)}(?![\w.-])", text) is not None


def check(manifest: Path, manifests: list[Path], files: list[Path]) -> list[str]:
    root = manifest.parent
    document = json.loads(read(manifest))
    declared = {**document.get("dependencies", {}), **document.get("devDependencies", {})}
    optional = document.get("optionalDependencies", {})
    peers = document.get("peerDependencies", {})
    lock = root / "package-lock.json"
    installed = json.loads(read(lock)).get("packages", {}) if lock.is_file() else {}

    nested = [m.parent for m in manifests if m.parent != root and m.parent.is_relative_to(root)]
    own = [f for f in files if f.is_relative_to(root) and not any(f.is_relative_to(n) for n in nested)]
    source = {f: COMMENT.sub("", read(f)) for f in own if f.suffix in SOURCE}
    # Config outside the package may still run its tools: a Makefile, a workflow, a hook.
    config = "\n".join(
        read(f) for f in files
        if (f.suffix in CONFIG or f.name in CONFIG_NAMES) and f.name not in ("package.json", "package-lock.json")
    )
    # An override pins someone else's copy, so it is not a use of ours.
    settings = {k: v for k, v in document.items() if k != "overrides" and "ependencies" not in k}
    config += "\n" + json.dumps(settings)
    code = "\n".join(source.values())

    imported: dict[str, Path] = {}
    for path, text in source.items():
        for specifier in SPECIFIER.findall(text):
            if not specifier.startswith((".", "/", "node:")):
                imported.setdefault(package_of(specifier), path)

    def entry(package: str) -> dict:
        return installed.get(f"node_modules/{package}", {})

    needed_as_peer = {peer for package in declared for peer in entry(package).get("peerDependencies", {})}

    def used(package: str) -> bool:
        if package in imported or package in needed_as_peer:
            return True
        if package.startswith("@types/"):
            runtime = runtime_name(package)
            return runtime == "node" or runtime in declared or runtime in imported
        return any(names(code, n) or names(config, n) for n in {package, *entry(package).get("bin", {})})

    problems = [
        f"{manifest}: {package} is declared but nothing uses it - npm uninstall it"
        for package in sorted(declared) if not used(package)
    ]
    known = {document.get("name"), *declared, *optional, *peers}
    problems += [
        f"{path}: imports {package}, which {manifest} does not declare - add it at the locked version"
        for package, path in sorted(imported.items())
        if package not in known and f"node_modules/{package}" in installed
    ]
    return problems


def main() -> int:
    files = tracked()
    manifests = [f for f in files if f.name == "package.json"]
    problems = [p for manifest in manifests for p in check(manifest, manifests, files)]
    if problems:
        print("::error::npm dependencies do not match what the code uses")
        print("\n".join(f"  {p}" for p in problems))
        return 1
    print("✓ npm dependencies match what the code uses")
    return 0


if __name__ == "__main__":
    sys.exit(main())
