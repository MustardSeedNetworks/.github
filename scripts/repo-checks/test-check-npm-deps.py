#!/usr/bin/env python3
"""Self-tests for the npm-deps repo check."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

RUN = Path(__file__).with_name("run.sh")


class NpmDepsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def write(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        # --force: a developer's global ignore file may list Makefile.
        subprocess.run(["git", "add", "--force", path], cwd=self.root, check=True)

    def package(self, dev: list[str], lock: dict[str, dict] | None = None, **rest: object) -> None:
        self.write("ui/package.json", json.dumps({"name": "ui", "devDependencies": dict.fromkeys(dev, "1.0.0"), **rest}))
        entries = {f"node_modules/{name}": {} for name in dev}
        entries.update({f"node_modules/{name}": value for name, value in (lock or {}).items()})
        self.write("ui/package-lock.json", json.dumps({"packages": entries}))

    def check(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(RUN), "npm-deps"], cwd=self.root, capture_output=True, text=True, check=False
        )

    def assert_fails(self, *wanted: str) -> None:
        result = self.check()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        for text in wanted:
            self.assertIn(text, result.stdout)

    def assert_passes(self) -> None:
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_unused_package_fails(self) -> None:
        self.package(["left-pad"])
        self.assert_fails("left-pad is declared but nothing uses it")

    def test_comment_override_and_longer_name_are_not_uses(self) -> None:
        self.package(["postcss"], overrides={"postcss": "1.0.0"})
        self.write("ui/a.ts", "// postcss used to run here\nimport x from '@tailwindcss/postcss';\n")
        self.assert_fails("postcss is declared but nothing uses it")

    def test_each_kind_of_import_is_a_use(self) -> None:
        self.package(["a", "@s/b", "c", "d", "e", "f"])
        self.write(
            "ui/src/x.tsx",
            "import a from 'a';\nimport type { B } from '@s/b/deep';\nimport 'c';\n"
            "const d = await import('d');\nexport { e } from \"e/sub\";\n",
        )
        self.write("ui/src/x.css", "@import 'f';\n")
        self.assert_passes()

    def test_binary_config_and_peer_are_uses(self) -> None:
        self.package(
            ["typescript", "@biomejs/biome", "addon", "host", "peer"],
            {
                "typescript": {"bin": {"tsc": "bin/tsc"}},
                "@biomejs/biome": {"bin": {"biome": "bin/biome"}},
                "host": {"peerDependencies": {"peer": ">=1"}},
            },
            scripts={"typecheck": "tsc -b"},
        )
        self.write("Makefile", "lint:\n\tcd ui && npx biome check\n")
        self.write("ui/.storybook/main.ts", "export default { addons: ['addon'] };\nimport 'host';\n")
        self.assert_passes()

    def test_types_follow_their_runtime_package(self) -> None:
        self.package(["@types/node", "@types/babel__core", "@babel/core"])
        self.write("ui/a.ts", "import '@babel/core';\n")
        self.assert_passes()
        self.package(["@types/jscodeshift"])
        self.assert_fails("@types/jscodeshift is declared but nothing uses it")

    def test_undeclared_import_fails_and_an_alias_does_not(self) -> None:
        self.package([], {"user-event": {}})
        self.write("ui/a.test.ts", "import en from '@locales/en';\nimport fs from 'node:fs';\n")
        self.assert_passes()
        self.write("ui/b.test.ts", "import u from 'user-event';\n")
        self.assert_fails("ui/b.test.ts: imports user-event, which ui/package.json does not declare")

    def test_no_package_json_passes(self) -> None:
        self.assert_passes()


if __name__ == "__main__":
    unittest.main()
