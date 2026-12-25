"""Writes each PowerShell step of the proof's workflow and the MSI actions to a file of its own."""
import pathlib
import re
import sys

import yaml

out = pathlib.Path(sys.argv[1])
out.mkdir(parents=True)
for name in (".github/workflows/proof.yml", ".github/actions/windows-msi/action.yml", ".github/actions/windows-msi-smoke/action.yml"):
    doc = yaml.safe_load(pathlib.Path(name).read_text())
    for job in [doc["runs"]] if "runs" in doc else doc["jobs"].values():
        for step in job["steps"]:
            if step.get("shell") == "pwsh":
                title = re.sub(r"\W+", "-", f"{pathlib.Path(name).parent.name}-{step.get('name', 'step')}")
                (out / f"{title}.ps1").write_text(re.sub(r"\$\{\{.*?\}\}", "x", step["run"]))
