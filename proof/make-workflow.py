"""Writes .github/workflows/proof.yml: the self-test's jobs from ci.yml, as they are, and the ones for this proof alone."""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
ci = (ROOT / ".github/workflows/ci.yml").read_text()
jobs = ci[ci.index("  windows-msi-package:\n"):ci.index("  # The delivery rules on this repo's own PRs")]
jobs, n = re.subn(r"    needs: windows-msi-changes\n    if: .*\n", "    needs: parse\n", jobs)
assert n == 1
(ROOT / ".github/workflows/proof.yml").write_text(
    (ROOT / "proof/head.yml").read_text() + jobs.rstrip() + "\n\n" + (ROOT / "proof/jobs.yml").read_text())
