"""Diagnosis: what repairs a failed self-update, and does an update that the scheduled task runs work?"""

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

from common import fetched_packages, prepare_browser
from windows import DATA, PRODUCTS, PROGRAMS, Acceptance

parser = argparse.ArgumentParser()
parser.add_argument("--product", required=True)
parser.add_argument("--releases", type=Path, required=True)
parser.add_argument("--case", choices=["task", "owner-then-msi", "msi-then-owner"], required=True)
args = parser.parse_args()
args.releases = args.releases.resolve()
product = next(p for p in PRODUCTS if p.name == args.product)
old, new = fetched_packages(product.name, args.releases, "*-windows-amd64.msi")
run = Acceptance({product.name: (old, new)}, prepare_browser(Path(os.environ["RUNNER_TEMP"]) / "win-selfupdate"))
exe = str(PROGRAMS / product.binary)


def command(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([exe, *arguments], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1200, check=False)


def give_back() -> None:
    done = subprocess.run(["icacls.exe", str(DATA / product.data), "/setowner", "*S-1-5-32-544", "/T", "/C", "/Q"],
                          capture_output=True, text=True, check=False)
    run.check(done.returncode == 0, f"{product.name}: the data folder goes back to Administrators", (done.stdout + done.stderr)[-600:])


def repaired(what: str) -> None:
    run.install(product, new, what)
    now = run.version(product)
    run.check(now not in ("", was), f"{product.name}: it runs {now}")
    run.sign_in(product, "after the repair")
    print(run.service_errors(product), flush=True)


run.install(product, old, "previous release")
was = run.version(product)
run.set_up(product)

if args.case == "task":
    asked = command("update", "--mode", "automatic", "--source", str(args.releases))
    run.check(asked.returncode == 0, f"{product.name}: automatic updates can be chosen", (asked.stdout + asked.stderr)[-600:])
    started = run.ps(f"Start-ScheduledTask -TaskName '{product.title} Update' -ErrorAction Stop")
    run.check(started.returncode == 0 and not started.stderr.strip(), f"{product.name}: the update task starts", started.stderr[-600:])
    now = was
    for _ in range(240):
        time.sleep(1)
        now = run.version(product)
        if now not in ("", was):
            break
    run.check(now not in ("", was), f"{product.name}: the task updates {was} to {now}")
    print(run.ps(f"Get-ChildItem -Recurse -Force '{DATA / product.data}' | Get-Acl | "
                 "ForEach-Object { $_.Owner + '  ' + $_.Path }").stdout, flush=True)
    if now == was:
        # The same command as the task's, to see what it says.
        again = command("update", "--scheduled")
        print(again.returncode, (again.stdout + again.stderr)[-1500:], flush=True)
    print(run.ps(f"Get-ScheduledTaskInfo -TaskName '{product.title} Update' | Format-List; "
                 f"Get-ChildItem -Recurse '{DATA / product.data}' -Filter update-status.json | Get-Content").stdout, flush=True)
    print(run.service_errors(product), flush=True)
    run.sign_in(product, "after the update")
else:
    done = command("update", "--source", str(args.releases))
    time.sleep(5)
    run.check(done.returncode != 0 and run.version(product) == "", f"{product.name}: the update breaks {was}, as before",
              (done.stdout + done.stderr)[-800:])
    if args.case == "msi-then-owner":
        ok, detail = run.msi("/i", new)
        print(f"the .msi alone: {ok}", flush=True)
    give_back()
    repaired("new release's .msi after that")
sys.exit(1 if run.finish() else 0)
