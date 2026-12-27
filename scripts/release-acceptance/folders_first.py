"""An install by hand on Windows over files that the service would refuse."""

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
import threading
import time
from pathlib import Path

from common import prepare_browser
from windows import DATA, PRODUCTS, PROGRAMS, Acceptance, Product

ADMINISTRATORS = "S-1-5-32-544"
BASH = str(PROGRAMS / "Git/bin/bash.exe")


class Proof(Acceptance):
    def __init__(self, product: Product, old: Path, new: Path):
        super().__init__({product.name: (old, new)}, prepare_browser(Path(os.environ["RUNNER_TEMP"]) / "git-bash"))
        self.product, self.old, self.new = product, old, new
        self.exe = PROGRAMS / product.binary

    def named(self, what: str) -> str:
        return f"{self.product.name}: {what}"

    def owner(self, path: Path) -> str:
        return self.ps(f"(Get-Acl -LiteralPath '{path}').GetOwner([Security.Principal.SecurityIdentifier]).Value").stdout.strip()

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
        run = subprocess.run([BASH, "-c", f"'{self.exe.as_posix()}' update --mode check"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, check=False)
        self.check(run.returncode == 0, self.named("the update settings can be saved from Git Bash"), (run.stdout + run.stderr)[-600:])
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

    def left_by_a_command(self) -> list[Path]:
        """Files that the account can change, as a command run by hand leaves them. The installer repairs these and no others."""
        root = DATA / self.product.data
        backups = root / ("data" if self.product.name == "seed" else "")
        files = [backups / "left.tar.gz", root / "certs/server.crt", root / "certs/server.key"]
        files[0].write_text("a backup", encoding="utf-8")
        for path in files:
            subprocess.run(["icacls.exe", str(path), "/grant", f"{os.environ['USERNAME']}:F"], capture_output=True, check=True)
            self.check(self.open_to_me(path), self.named(f"{path.name} can be changed by the account"))
        return files

    def open_to_me(self, path: Path) -> bool:
        return os.environ["USERNAME"].lower() in subprocess.run(["icacls.exe", str(path)], capture_output=True, text=True, check=True).stdout.lower()

    def said(self) -> str:
        return self.ps(f"Get-WinEvent -FilterHashtable @{{LogName='Application'; ProviderName='{self.product.service}'; StartTime=(Get-Date).AddMinutes(-3)}} "
                       "-ErrorAction SilentlyContinue | Where-Object Message -Match 'nothing was installed' | Select-Object -First 1 -ExpandProperty Message").stdout.strip()

    def refused_then_repaired(self) -> None:
        self.install(self.product, self.old, "previous release")
        self.set_up(self.product)
        settings = self.settings_from_git_bash()
        left = self.left_by_a_command()
        was, pid, before = self.version(self.product), self.pid(self.product), self.data()

        ok, detail = self.msi("/i", self.new)
        print(f"      installer passed: {ok}; {was} before; {self.state()}", flush=True)
        self.check(not ok, self.named("the new .msi refuses the data"), detail)
        self.check("nothing was changed. The reason is in the Application event log" in detail or self.window_text(), self.named("the installer says where the reason is"), detail)
        said = self.said()
        print("      event log: " + said, flush=True)
        self.check(self.pid(self.product) == pid and self.version(self.product) == was, self.named("the service runs on in the same process"), self.state())
        self.compare_data(before, "after the refused .msi")
        self.check(self.owner(settings) not in (ADMINISTRATORS, "S-1-5-18"), self.named("the settings are not repaired"))
        for path in left:
            self.check(not self.open_to_me(path), self.named(f"{path.name} is repaired"))

        advice = re.search(r"(?:takeown|icacls) .+", said)
        if self.check(bool(advice), self.named("the event log gives a command"), said) and advice:
            done = self.ps(advice[0])
            print(f"      {advice[0].strip()}: {done.returncode}; the settings belong to {self.owner(settings)}", flush=True)
        # The old service reads its certificate and key again, without an upgrade.
        self.restart(self.product)
        before = self.data()
        ok, detail = self.msi("/i", self.new)
        self.check(ok, self.named("the new .msi installs after that command"), detail)
        self.check(self.wait_up(self.product), self.named("the service runs after the new .msi"), self.service_errors(self.product))
        self.check(self.version(self.product) not in ("", was), self.named("the new version runs"), self.state())
        self.compare_data(before, "after the new .msi")
        self.sign_in(self.product, "after the new .msi")

    def window_text(self) -> bool:
        log = self.logs / f"{self.new.stem}-i.log"
        return "nothing was changed. The reason is in the Application event log" in log.read_text(encoding="utf-16", errors="replace")

    def published(self) -> None:
        """Two published releases: does an upgrade by hand leave the product down?"""
        self.install(self.product, self.old, "previous release")
        self.set_up(self.product)
        self.settings_from_git_bash()
        was = self.version(self.product)
        ok, detail = self.msi("/i", self.new)
        self.wait_up(self.product)
        print(f"RESULT installer passed: {ok}; {was} before; {self.state()}\n{detail[-300:]}\n{self.service_errors(self.product)[-900:]}", flush=True)

    def under_the_updater(self, releases: Path) -> None:
        """A file that the service refuses appears after the updater has stopped the service, so only the installer's step sees it."""
        self.install(self.product, self.old, "previous release")
        self.set_up(self.product)
        was, before = self.version(self.product), self.data()
        planted = DATA / self.product.data / "planted.txt"

        def plant() -> None:
            until = time.monotonic() + 300
            while time.monotonic() < until:
                if "RUNNING" not in subprocess.run(["sc.exe", "query", self.product.service], capture_output=True, text=True, check=False).stdout:
                    planted.write_text("planted", encoding="utf-8")
                    subprocess.run(["icacls.exe", str(planted), "/grant", "*S-1-5-32-545:M"], capture_output=True, check=True)
                    print("      planted once the service had stopped", flush=True)
                    return
                time.sleep(0.05)

        planter = threading.Thread(target=plant)
        planter.start()
        code, said = self.update(releases)
        planter.join()
        print(f"      update exited {code}: {said[-2500:]}\n      event log: {self.said()}\n      {self.state()}", flush=True)
        self.check(code != 0, self.named("the update fails"), said[-600:])
        self.check("planted.txt" in self.said(), self.named("the installer's step refused the file"), self.said())
        print(f"RESULT after the refusal under the updater: {self.state()}; the file is there: {planted.exists()}\n{self.service_errors(self.product)[-1500:]}", flush=True)
        planted.unlink(missing_ok=True)
        if not self.version(self.product):
            started = self.ps(f"Start-Service {self.product.service}")
            print("      started by hand:", started.stderr[-300:], flush=True)
        self.check(self.wait_up(self.product) and self.version(self.product) == was, self.named("the older version runs without the file"), self.state())
        self.sign_in(self.product, "after the undone update")
        self.compare_data(before, "after the undone update")
        code, said = self.update(releases)
        self.wait_up(self.product)
        print(f"      update exited {code}: {said[-1500:]}", flush=True)
        self.check(code == 0 and self.version(self.product) not in ("", was), self.named("the next update goes through"), self.state())
        self.sign_in(self.product, "after the update")

    def update(self, releases: Path) -> tuple[int, str]:
        run = subprocess.run([str(self.exe), "update", "--source", str(releases)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1200, check=False)
        return run.returncode, (run.stdout + run.stderr).strip()


parser = argparse.ArgumentParser()
parser.add_argument("--product", required=True)
parser.add_argument("--old", type=Path, required=True)
parser.add_argument("--new", type=Path, required=True)
parser.add_argument("--published", action="store_true")
parser.add_argument("--updater", type=Path)
args = parser.parse_args()
proof = Proof(next(p for p in PRODUCTS if p.name == args.product), args.old.resolve(), args.new.resolve())
if args.updater:
    proof.under_the_updater(args.updater.resolve())
elif args.published:
    proof.published()
else:
    proof.refused_then_repaired()
sys.exit(1 if proof.finish([]) else 0)
