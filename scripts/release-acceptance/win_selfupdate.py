"""Diagnosis: the previous release updates itself, and what the new .msi repairs."""

import argparse
import os
import subprocess
import sys
from pathlib import Path

from common import fetched_packages, prepare_browser
from windows import DATA, PRODUCTS, PROGRAMS, Acceptance

parser = argparse.ArgumentParser()
parser.add_argument("--product", required=True)
parser.add_argument("--releases", type=Path, required=True)
args = parser.parse_args()
args.releases = args.releases.resolve()
product = next(p for p in PRODUCTS if p.name == args.product)
old, new = fetched_packages(product.name, args.releases, "*-windows-amd64.msi")
run = Acceptance({product.name: (old, new)}, prepare_browser(Path(os.environ["RUNNER_TEMP"]) / "win-selfupdate"))


def state(when: str) -> None:
    print(f"--- {when}")
    print(run.ps(f"""
"new files belong to: $([Security.Principal.WindowsIdentity]::GetCurrent().Owner.Translate([Security.Principal.NTAccount]))"
Get-Service {product.service} | ForEach-Object {{ "service $($_.Status)" }}
"environment names: $((Get-ItemProperty 'HKLM:\\SYSTEM\\CurrentControlSet\\Services\\{product.service}').Environment | ForEach-Object {{ ($_ -split '=')[0] }})"
Get-ChildItem '{(PROGRAMS / product.binary).parent}' | ForEach-Object {{ "$($_.Name) $($_.Length)" }}
Get-ChildItem -Recurse -Force '{DATA / product.data}' | ForEach-Object {{ "$((Get-Acl $_.FullName).Owner)  $($_.FullName)" }}
""").stdout, flush=True)


run.install(product, old, "previous release")
was = run.version(product)
run.set_up(product)
state("before the update")
done = subprocess.run([str(PROGRAMS / product.binary), "update", "--source", str(args.releases)], capture_output=True, text=True,
                      encoding="utf-8", errors="replace", timeout=1200, check=False)
now = run.version(product) if done.returncode else (run.wait_up(product) and run.version(product))
run.check(done.returncode == 0 and now not in ("", was, False), f"{product.name}: {was} updates itself to {now}",
          (done.stdout + done.stderr)[-2500:])
state("after the update")
print(run.service_errors(product), flush=True)
run.install(product, new, "new release's .msi over that")
run.check(run.version(product) not in ("", was), f"{product.name}: it runs {run.version(product)}")
run.sign_in(product, "after the .msi")
state("after the .msi")
print(run.service_errors(product), flush=True)
sys.exit(1 if run.finish() else 0)
