#!/usr/bin/env python3
"""Self-test for the apt-install action against mirrors that are out of step:
runs its real step with real apt, in a container with local repositories.

The amd64 mirror still has libskew 1 and the arm64 one already has libskew 2 as
well. libskew is `Multi-Arch: same` and installed, as libgcc-s1 was in
MustardSeedNetworks/niac-go#3462."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ACTION = Path(__file__).resolve().parent.parent / ".github/actions/apt-install/action.yml"
STEP = textwrap.dedent(ACTION.read_text().split("      run: |\n")[1])
ENGINE = os.environ.get("ENGINE") or shutil.which("docker") or shutil.which("podman") or "docker"

# The release container's suite, and the one after it, whose apt has another
# dependency solver.
IMAGES = ("docker.io/library/ubuntu:24.04", "docker.io/library/ubuntu:26.04")

SETUP = r"""
set -euo pipefail
deb() { # NAME VERSION ARCH SUITE [DEPENDS]
  mkdir -p "/tmp/$1/DEBIAN" "/repo/$4"
  {
    printf 'Package: %s\nVersion: %s\nArchitecture: %s\nMulti-Arch: same\n' "$1" "$2" "$3"
    printf 'Maintainer: t <t@example.com>\nDescription: t\n'
    [ -z "${5:-}" ] || printf 'Depends: %s\n' "$5"
  } >"/tmp/$1/DEBIAN/control"
  dpkg-deb -b "/tmp/$1" "/repo/$4/$1_$2_$3.deb" >/dev/null
}
index() { # SUITE
  (cd "/repo/$1" && for f in *.deb; do
    dpkg-deb -f "$f"
    printf 'Filename: ./%s\nSize: %s\nSHA256: %s\n\n' "$f" "$(stat -c %s "$f")" "$(sha256sum "$f" | cut -d' ' -f1)"
  done >Packages)
}
dpkg --add-architecture arm64
rm -rf /etc/apt/sources.list /etc/apt/sources.list.d/*
deb libskew 1 amd64 old
deb libskew "$OLDEST_ARM64" arm64 old
deb libskew 2 arm64 new
deb skewapp 1 amd64 old libskew
deb skewapp 1 arm64 old libskew
index old
index new
for suite in old new; do echo "deb [trusted=yes] file:/repo/$suite ./"; done >/etc/apt/sources.list
apt-get update -qq
apt-get install -y -qq libskew:amd64 >/dev/null
"""

REPORT = r"""
echo "status=$?"
dpkg-query -W -f 'installed=${Package}:${Architecture}=${Version}\n' | grep skew
ls /etc/apt/preferences.d | sed 's/^/pins=/'
"""


class MirrorSkew(unittest.TestCase):
    def run_step(self, image: str, oldest_arm64: str) -> str:
        env = {
            "OLDEST_ARM64": oldest_arm64,
            "PACKAGES": "skewapp skewapp:arm64",
            "NO_RECOMMENDS": "false",
            "CUSTOM_CMD": "",
            "ATTEMPTS": "2",
            "RETRY_DELAY": "0",
            "CMD_TIMEOUT": "60",
            "DO_UPDATE": "true",
            "MAX_CMD_TIMEOUT": "",
            "MIN_KBPS": "400",
            "MIRROR_FALLBACK": "true",
        }
        with tempfile.TemporaryDirectory() as tmp:
            for name, body in (("setup.sh", SETUP), ("step.sh", STEP), ("report.sh", REPORT)):
                (Path(tmp) / name).write_text(body)
            result = subprocess.run(
                (
                    *ENGINE.split(), "run", "--rm", "--platform", "linux/amd64", "-v", f"{tmp}:/t:ro,z",
                    *(arg for key, value in env.items() for arg in ("-e", f"{key}={value}")),
                    image, "bash", "-c", "bash /t/setup.sh || exit 9; bash /t/step.sh 2>&1; . /t/report.sh",
                ),
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def test_a_skewed_mirror_is_retried_on_the_installed_versions(self) -> None:
        for image in IMAGES:
            with self.subTest(image):
                out = self.run_step(image, "1")
                self.assertIn("status=0", out, out)
                self.assertIn("installed=libskew:arm64=1", out, out)
                self.assertIn("installed=skewapp:arm64=1", out, out)
                self.assertNotIn("pins=99-ci-mirror-skew", out, out)

    def test_it_fails_when_the_installed_version_is_gone(self) -> None:
        for image in IMAGES:
            with self.subTest(image):
                out = self.run_step(image, "0.9")
                self.assertIn("status=1", out, out)
                self.assertIn("::error::apt step failed after 2 attempts", out, out)


if __name__ == "__main__":
    unittest.main()
