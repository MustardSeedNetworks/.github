"""A product on Windows with update settings that Git Bash wrote, so that they belong to the person's own account."""

import argparse
import contextlib
import hashlib
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from common import prepare_browser
from windows import DATA, PRODUCTS, PROGRAMS, Acceptance, Product

ADMINISTRATORS = "S-1-5-32-544"
BASH = str(PROGRAMS / "Git/bin/bash.exe")


class Proof(Acceptance):
    def __init__(self, product: Product, old: Path, new: Path, releases: Path):
        super().__init__({product.name: (old, new)}, prepare_browser(Path(os.environ["RUNNER_TEMP"]) / "git-bash"))
        self.product, self.old, self.new, self.releases = product, old, new, releases
        self.exe = PROGRAMS / product.binary

    def named(self, what: str) -> str:
        return f"{self.product.name}: {what}"

    def owner(self, path: Path) -> str:
        return self.ps(f"(Get-Acl -LiteralPath '{path}').GetOwner([Security.Principal.SecurityIdentifier]).Value").stdout.strip()

    def update(self, shell: str, *args: str) -> tuple[int, str]:
        quoted = " ".join(f"'{a}'" for a in args)
        command = {"PowerShell": ["pwsh", "-NoProfile", "-Command", f"& '{self.exe}' update {quoted}; exit $LASTEXITCODE"],
                   "Git Bash": [BASH, "-c", f"'{self.exe.as_posix()}' update {quoted}"]}[shell]
        run = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900, check=False)
        return run.returncode, (run.stdout + run.stderr).strip()

    def state(self) -> str:
        status = self.ps(f"(Get-Service {self.product.service}).Status").stdout.strip()
        return f"service {status or 'missing'}, pid {self.pid(self.product)}, answers as {self.version(self.product) or 'nothing'}"

    def data(self) -> dict[str, str]:
        """Each file's content, and of a database its schema and each table's rows. Databases are read from a copy, so nothing is made beside them."""
        found, root = {}, DATA / self.product.data
        for path in sorted(p for p in root.rglob("*") if p.is_file()):
            name = path.relative_to(root).as_posix()
            if name.endswith(("-wal", "-shm")):
                continue
            try:
                content = path.read_bytes()
            except OSError as error:
                found[name] = f"unreadable: {error.strerror}"
                continue
            if not content.startswith(b"SQLite format 3"):
                found[name] = hashlib.sha256(content).hexdigest()
                continue
            with tempfile.TemporaryDirectory() as copy, contextlib.suppress(PermissionError):
                target = Path(copy) / "copy.db"
                target.write_bytes(content)
                wal = path.with_name(path.name + "-wal")
                if wal.exists():
                    shutil.copyfile(wal, target.with_name("copy.db-wal"))
                with contextlib.closing(sqlite3.connect(target)) as db:
                    db.text_factory = bytes
                    found[f"{name}: schema version"] = str(db.execute("PRAGMA user_version").fetchone()[0])
                    for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name").fetchall():
                        table = table.decode()
                        try:
                            rows = sorted(map(repr, db.execute(f'SELECT * FROM "{table}"')))
                        except sqlite3.Error as error:
                            rows = [str(error)]
                        found[f"{name}: {table}"] = f"{len(rows)} rows {hashlib.sha256(chr(10).join(rows).encode()).hexdigest()[:12]}"
        return found

    def compare_data(self, before: dict[str, str], when: str) -> None:
        after = self.data()
        gone = sorted(before.keys() - after.keys())
        changed = [f"{name}: {before[name][:24]} -> {after[name][:24]}" for name in sorted(before.keys() & after.keys()) if before[name] != after[name]]
        print(f"      data {when}: {len(before)} files and tables before, {len(after)} after; changed:", *changed or ["none"], "new:",
              *sorted(after.keys() - before.keys()) or ["none"], sep="\n        ", flush=True)
        self.check(bool(before) and not gone, self.named(f"no file or table is gone {when}"), "\n".join(gone))

    def settings_from_git_bash(self) -> Path:
        code, said = self.update("Git Bash", "--mode", "check")
        self.check(code == 0, self.named("the update settings can be saved from Git Bash"), said[-600:])
        path = next((DATA / self.product.data).rglob("update.json"))
        print(f"      saved by the product itself, it belongs to {self.owner(path)}", flush=True)
        text = path.read_text(encoding="utf-8")
        subprocess.run([BASH, "-c", f"rm -f '{path.as_posix()}' && cat >'{path.as_posix()}'"], input=text, text=True, check=True)
        owner = self.owner(path)
        # Without this the rest shows nothing.
        if not self.check(owner not in ("", ADMINISTRATORS, "S-1-5-18"), self.named("a file that Git Bash writes belongs to the account"), owner):
            raise SystemExit(1)
        print(f"      written by Git Bash, it belongs to {owner}", flush=True)
        return path

    def begin(self) -> Path:
        self.install(self.product, self.old, "previous release")
        self.set_up(self.product)
        return self.settings_from_git_bash()

    def installs(self, what: str) -> bool:
        was, before = self.version(self.product), self.data()
        ok, detail = self.msi("/i", self.new)
        self.compare_data(before, f"after the new .msi {what}")
        up = self.wait_up(self.product)
        now = self.version(self.product)
        print(f"      installer passed: {ok}; {was} before; {self.state()}", flush=True)
        self.check(ok, self.named(f"the new .msi installs {what}"), detail)
        self.check(up, self.named(f"the service runs after the new .msi {what}"), self.service_errors(self.product))
        self.check(ok and now not in ("", was), self.named(f"the new version runs {what}"), now)
        return up

    def existing_file(self) -> None:
        path = self.begin()
        advice = ""
        for shell in ("PowerShell", "Git Bash"):
            pid = self.pid(self.product)
            code, said = self.update(shell, "--source", str(self.releases))
            time.sleep(5)
            print(f"      update from {shell} exited {code}: {said[-900:]}\n      {self.state()}", flush=True)
            self.check(code != 0 and "nothing was changed" in said, self.named(f"an update from {shell} refuses the file"), said[-900:])
            self.check(self.version(self.product) != "" and self.pid(self.product) == pid,
                       self.named(f"the service runs on, untouched, after the refusal from {shell}"), self.state())
            found = re.search(r"(?:takeown|icacls) .+", said)
            advice = found[0].strip() if found else advice
        if self.check(bool(advice), self.named("the refusal gives a command")):
            done = self.ps(advice)
            print(f"      {advice}: {done.returncode}; now it belongs to {self.owner(path)}", flush=True)
            code, said = self.update("PowerShell", "--source", str(self.releases))
            # This package is not signed, so being asked for the signature is as far as it gets.
            self.check(code != 0 and "nothing was changed" not in said, self.named("after that command the update goes on to the download"), said[-900:])
            print(f"      {said[-500:]}", flush=True)
            self.restart(self.product)
        self.settings_from_git_bash()
        if not self.installs("over the file as it is"):
            print("      " + advice.replace("\n", " "), self.ps(f"{advice}; Start-Service {self.product.service}").stderr[-600:], self.state(), flush=True)
            self.wait_up(self.product)
            self.sign_in(self.product, "after the repair")
            self.installs("after that repair")
            self.sign_in(self.product, "after the repair and the new .msi")
        else:
            print(f"      now it belongs to {self.owner(path)}", flush=True)
            self.sign_in(self.product, "after that")
            self.restart(self.product)

    def repaired_first(self) -> None:
        path = self.begin()
        done = subprocess.run(["icacls.exe", str(DATA / self.product.data), "/setowner", f"*{ADMINISTRATORS}", "/T", "/C", "/Q"],
                              capture_output=True, text=True, check=False)
        self.check(done.returncode == 0 and self.owner(path) == ADMINISTRATORS, self.named("icacls gives the data back to Administrators"), done.stdout + done.stderr)
        self.installs("after icacls")
        self.sign_in(self.product, "after icacls and the new .msi")
        self.restart(self.product)

    def clear(self) -> None:
        for package in (self.new, self.old):
            self.msi("/x", package, "PURGE=1")
        print(f"      data folder left: {(DATA / self.product.data).exists()}", flush=True)


parser = argparse.ArgumentParser()
parser.add_argument("--product", required=True)
parser.add_argument("--old", type=Path, required=True)
parser.add_argument("--new", type=Path, required=True)
parser.add_argument("--releases", type=Path, required=True)
args = parser.parse_args()
proof = Proof(next(p for p in PRODUCTS if p.name == args.product), args.old.resolve(), args.new.resolve(), args.releases.resolve())
print("== the file is there already", flush=True)
proof.existing_file()
proof.clear()
print("== icacls before the update", flush=True)
proof.repaired_first()
sys.exit(1 if proof.finish([]) else 0)
