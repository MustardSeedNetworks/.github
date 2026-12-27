#!/usr/bin/env python3
"""Self-tests for the list of licenses of the software built into a product."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

CHECKER = Path(__file__).with_name("check-built-in-licenses.py")
LIST = "ui/licenses.txt"

CONFIG = """\
product = "Sprout"
package = "."
page = "ui"
node_modules = "web/node_modules"
list = "ui/licenses.txt"

[[system]]
name = "Linux"
goos = "linux"
goarch = ["amd64", "arm64"]
cgo = false

[[system]]
name = "Windows"
goos = "windows"
goarch = ["amd64"]
cgo = false

[[part]]
name = "vendor list"
text = "texts/vendor-list.txt"
mark = "vendor-list-mark"
"""

MAIN = """\
package main

import (
	"embed"
	"fmt"

	"example.test/both"
	"example.test/both/used"
)

//go:embed all:ui
var page embed.FS

func main() { fmt.Println(both.Name, used.Name, "vendor-list-mark", page) }
"""

# Each module's files; the text under unused/ belongs to a package nobody imports.
MODULES = {
    "example.test/both@v1.0.0": {
        "both.go": 'package both\n\nconst Name = "both"\n',
        "LICENSE": "License of both\n",
        "NOTICE": "Notice of both\n",
        "used/used.go": 'package used\n\nconst Name = "used"\n',
        "used/LICENSE": "License of the used part\n",
        "unused/unused.go": "package unused\n",
        "unused/LICENSE": "License of the unused part\n",
    },
    "example.test/both@v1.1.0": {
        "both.go": 'package both\n\nconst Name = "both"\n',
        "LICENSE": "License of both\n",
        "used/used.go": 'package used\n\nconst Name = "used"\n',
    },
    "example.test/onlywindows@v0.2.0": {
        "only.go": 'package onlywindows\n\nconst Name = "only"\n',
        "COPYING": "License of both\n",
    },
}


def put(folder: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        file = folder / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")


def module_proxy(folder: Path) -> None:
    for module, files in MODULES.items():
        path, version = module.split("@")
        go_mod = f"module {path}\n\ngo 1.25\n"
        put(folder / path / "@v", {f"{version}.info": json.dumps({"Version": version}), f"{version}.mod": go_mod})
        with zipfile.ZipFile(folder / path / "@v" / f"{version}.zip", "w") as packed:
            for name, text in {**files, "go.mod": go_mod}.items():
                packed.writestr(f"{module}/{name}", text)


class BuiltInLicensesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        shared = tempfile.TemporaryDirectory()
        cls.addClassCleanup(shared.cleanup)
        root = Path(shared.name)
        module_proxy(root / "proxy")
        cls.env = {
            **os.environ,
            "GOPROXY": f"file://{root / 'proxy'}",
            "GOMODCACHE": str(root / "modules"),
            "GOFLAGS": "-mod=mod -modcacherw",
            "GONOSUMDB": "*",
            "GOWORK": "off",
            "GITHUB_ACTIONS": "",
        }

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        put(
            self.root,
            {
                "go.mod": "module example.test/sprout\n\ngo 1.25\n\n"
                "require (\n\texample.test/both v1.0.0\n\texample.test/onlywindows v0.2.0\n)\n",
                "main.go": MAIN,
                "main_windows.go": 'package main\n\nimport _ "example.test/onlywindows"\n',
                "scripts/built-in-software.toml": CONFIG,
                "texts/vendor-list.txt": "Terms of the vendor list\n",
                "web/node_modules/leaf/package.json": '{"name": "leaf", "version": "2.0.0"}',
                "web/node_modules/leaf/LICENSE": "License of leaf\n",
                "web/node_modules/twig/node_modules/leaf/package.json": '{"name": "leaf", "version": "1.0.0"}',
                "web/node_modules/twig/node_modules/leaf/LICENSE": "License of the older leaf\n",
                "web/node_modules/@type/face/package.json": '{"name": "@type/face", "version": "5.0.1"}',
                "web/node_modules/@type/face/LICENSE": "License of the font\n",
                "web/node_modules/@type/face/files/face.woff2": "the font",
                "web/node_modules/wind/package.json": '{"name": "wind", "version": "4.1.0"}',
                "web/node_modules/wind/LICENSE": "License of wind\n",
                "web/public/logo.png": "our own logo",
                "ui/index.html": "<!doctype html>",
                "ui/logo.png": "our own logo",
                "ui/assets/face-Ab12.woff2": "the font",
                "ui/assets/index-Cd34.css": "/*! wind v4.1.0 | MIT License */ body{}",
            },
        )
        self.page_holds(("leaf", "1.0.0"))

    def page_holds(self, *packages: tuple[str, str]) -> None:
        entries = [{"name": name, "version": version} for name, version in packages]
        put(self.root, {"ui/.vite/license.json": json.dumps(entries)})

    def run_tool(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["python3", str(CHECKER), *args], cwd=self.root, env=self.env, capture_output=True, text=True, check=False
        )

    def write(self) -> str:
        done = self.run_tool("write")
        self.assertEqual(done.returncode, 0, done.stderr)
        return (self.root / LIST).read_text(encoding="utf-8")

    def assert_red(self, done: subprocess.CompletedProcess[str], *says: str) -> None:
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        for text in says:
            self.assertIn(text, done.stderr)

    def build(self) -> list[str]:
        programs = []
        for goos, goarch in (("linux", "amd64"), ("linux", "arm64"), ("windows", "amd64")):
            program = f"dist/{goos}-{goarch}"
            env = {**self.env, "GOOS": goos, "GOARCH": goarch, "CGO_ENABLED": "0"}
            subprocess.run(
                ["go", "build", "-trimpath", "-buildvcs=false", "-ldflags=-s -w", "-o", program, "."],
                cwd=self.root,
                env=env,
                check=True,
            )
            programs.append(program)
        return programs

    def test_the_list_names_what_goes_in(self) -> None:
        text = self.write()
        names, _, texts = text.partition("=" * 80)
        for line in (
            "  example.test/both v1.0.0  [",
            "  example.test/onlywindows v0.2.0 (Windows)  [",
            "  vendor list  [",
            "  leaf 1.0.0  [",
            "  @type/face 5.0.1  [",
            "  wind 4.1.0  [",
        ):
            self.assertIn(line, names)
        self.assertRegex(names, r"(?m)^  Go \d\S*  \[")
        self.assertNotIn("leaf 2.0.0", names)
        for own in ("Notice of both", "License of the used part", "License of the older leaf", "Terms of the vendor list"):
            self.assertEqual(texts.count(own), 1, own)
        self.assertNotIn("License of the unused part", texts)
        self.assertNotIn("License of leaf", texts)
        # Two modules with the same text share it, and it says whose it is.
        self.assertEqual(texts.count("\nLicense of both\n"), 1)
        self.assertRegex(texts, r"\] example\.test/both v1\.0\.0, example\.test/onlywindows v0\.2\.0\n")
        self.assertFalse((self.root / "ui/.vite/license.json").exists())

    def test_the_list_is_the_same_every_time(self) -> None:
        first = self.write()
        self.page_holds(("leaf", "1.0.0"))
        self.assertEqual(self.write(), first)

    def test_a_package_without_a_text_is_red_until_one_is_added(self) -> None:
        put(self.root, {"web/node_modules/bare/package.json": '{"name": "bare", "version": "3.0.0"}'})
        self.page_holds(("bare", "3.0.0"))
        self.assert_red(self.run_tool("write"), "no license text for: bare 3.0.0")

        put(
            self.root,
            {
                "texts/bare.txt": "License of bare\n",
                "scripts/built-in-software.toml": CONFIG + '\n[texts]\nbare = "texts/bare.txt"\n',
            },
        )
        self.assertIn("License of bare", self.write())

    def test_a_file_in_the_page_that_nobody_knows_is_red(self) -> None:
        put(self.root, {"ui/assets/stranger.woff2": "another font"})
        self.assert_red(self.run_tool("write"), "stranger.woff2")

    def test_a_static_library_needs_a_part(self) -> None:
        put(self.root, {".goreleaser.yml": "env: [CGO_LDFLAGS=/opt/x/lib/libpcap.a]\n"})
        self.assert_red(self.run_tool("write"), "libpcap.a", "no [[part]]")

    def test_data_without_a_license_says_where_it_is_from(self) -> None:
        numbers = '\n[[part]]\nname = "numbers"\nversion = "2026-12"\n'
        put(self.root, {"scripts/built-in-software.toml": CONFIG + numbers})
        self.assert_red(self.run_tool("write"), "numbers needs a text, or a note")

        put(self.root, {"scripts/built-in-software.toml": CONFIG + numbers + 'note = "From a public listing."\n'})
        self.assertIn("\n  numbers 2026-12\n      From a public listing.\n", self.write())
        done = self.run_tool("check", *self.build())
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_a_program_packed_beside_it_has_its_own_heading(self) -> None:
        tool = '\n[[part]]\nname = "tool"\nversion = "3.2"\nsystems = ["Linux"]\ntext = "texts/tool.txt"\nin = "beside"\n'
        put(self.root, {"texts/tool.txt": "License of tool\n", "scripts/built-in-software.toml": CONFIG + tool})
        text = self.write()
        self.assertRegex(text, r"\n\nBeside the program\n\n  tool 3\.2 \(Linux\)  \[\d+\]\n")
        self.assertIn("License of tool", text)
        done = self.run_tool("check", *self.build())
        self.assertEqual(done.returncode, 0, done.stderr)

        put(self.root, {"scripts/built-in-software.toml": CONFIG + tool.replace("beside", "elsewhere")})
        self.assert_red(self.run_tool("write"), "elsewhere")

    def test_a_page_without_its_own_list_is_red(self) -> None:
        (self.root / "ui/.vite/license.json").unlink()
        self.assert_red(self.run_tool("write"), "build.license")

    def test_finished_programs_match(self) -> None:
        self.write()
        done = self.run_tool("check", *self.build())
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_a_program_with_another_module_is_red(self) -> None:
        self.write()
        go_mod = self.root / "go.mod"
        go_mod.write_text(go_mod.read_text().replace("both v1.0.0", "both v1.1.0"))
        self.assert_red(
            self.run_tool("check", *self.build()),
            "dist/linux-amd64 holds example.test/both v1.1.0, which is not in the list",
            "the list names example.test/both v1.0.0, which is not in dist/windows-amd64",
        )

    def test_a_module_listed_for_the_wrong_system_is_red(self) -> None:
        text = self.write().replace("v0.2.0 (Windows)", "v0.2.0 (Linux)")
        put(self.root, {LIST: text})
        self.assert_red(
            self.run_tool("check", *self.build()),
            "dist/windows-amd64 holds example.test/onlywindows v0.2.0, which is not in the list",
            "the list names example.test/onlywindows v0.2.0, which is not in dist/linux-amd64",
        )

    def test_a_program_built_before_the_list_is_red(self) -> None:
        programs = self.build()
        self.write()
        self.assert_red(self.run_tool("check", *programs), "does not hold ui/licenses.txt")

    def test_a_part_that_is_not_in_the_program_is_red(self) -> None:
        put(self.root, {"main.go": MAIN.replace("vendor-list-mark", "nothing")})
        self.write()
        self.assert_red(self.run_tool("check", *self.build()), "vendor list is not in dist/linux-amd64")

    def test_every_system_needs_a_program(self) -> None:
        self.write()
        self.assert_red(self.run_tool("check", self.build()[0]), "no program for Windows was given")


if __name__ == "__main__":
    unittest.main()
