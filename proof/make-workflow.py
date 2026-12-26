"""Writes .github/workflows/proof.yml: the self-test's jobs from ci.yml, as they are, and the ones for this proof alone.

With the name of a job, only that one."""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
ci = (ROOT / ".github/workflows/ci.yml").read_text()
jobs = ci[ci.index("  windows-msi-package:\n"):ci.index("  # The delivery rules on this repo's own PRs")]
jobs, n = re.subn(r"    needs: windows-msi-changes\n    if: .*\n", "    needs: parse\n", jobs)
assert n == 1
jobs = jobs.rstrip() + "\n\n" + (ROOT / "proof/jobs.yml").read_text()
if only := sys.argv[1:]:
    blocks = re.split(r"^(?=  [\w-]+:\n)", jobs, flags=re.M)
    jobs = "".join(block for block in blocks if block.strip().partition(":")[0] in only)
    assert jobs
(ROOT / ".github/workflows/proof.yml").write_text((ROOT / "proof/head.yml").read_text() + jobs)
