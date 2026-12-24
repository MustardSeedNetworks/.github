"""Proof only: Trellis packages installed over each other on macOS, and back.

trellis_mac.py <released package> <folder with the built packages> <fixture>
"""
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from common import SETUP_LINK, browser_result, is_version, prepare_browser
from macos import PRODUCTS, Acceptance

TRELLIS = next(p for p in PRODUCTS if p.name == "trellis")
DB = f"{TRELLIS.data}/surveys.db"


class Proof(Acceptance):
    def ask(self, mode: str, **request: object) -> dict[str, object]:
        body = {"mode": mode, "origin": f"https://localhost:{TRELLIS.port}", "username": self.usernames.get("trellis", "admin"),
                "password": self.password, "screenshot": str(self.browser_dir / f"proof-{mode}.png"), **request}
        return browser_result(subprocess.run(["node", "trellis_mac.ts"], cwd=self.browser_dir, input=json.dumps(body),
                                             capture_output=True, text=True, timeout=400, check=False))

    def set_up_with_updates(self) -> None:
        output = self.sh(f"'{TRELLIS.binary}' setup link --wait 60s 2>&1").stdout
        link = re.findall(SETUP_LINK.format(port=TRELLIS.port), output)[0]
        done = self.browser(TRELLIS, "setup", link=link, updates="on")
        self.check(bool(done["ok"]), "trellis: setup with updates on", json.dumps(done))
        self.usernames["trellis"] = str(done.get("username", "admin"))

    def rows(self) -> str:
        """Every row of the survey database, goose's own table left out."""
        return self.sh(f"sqlite3 '{DB}' .dump | grep '^INSERT INTO' | grep -v goose_db_version").stdout

    def schema(self) -> str:
        return self.sh(f"sqlite3 '{DB}' 'select max(version_id) from goose_db_version'").stdout.strip()

    def over(self, package: Path, version: str) -> None:
        """Installs a package over the running one: surveys and sign-in stay."""
        rows, seen = self.rows(), self.ask("list")
        self.install(TRELLIS, package, f"{version} package over it")
        self.check(is_version(self.version(TRELLIS), version), f"trellis: {version} runs", self.version(TRELLIS))
        self.sign_in(TRELLIS, f"in {version}")
        now = self.ask("list")
        self.check(bool(now["ok"]) and now == seen, f"trellis: {version} lists the same surveys", f"{seen}\n{now}")
        self.check(bool(rows) and self.rows() == rows, f"trellis: {version} left every survey row as it was")

    def make(self, name: str, **request: object) -> None:
        got = self.ask("make", name=name, **request)
        self.check(bool(got["ok"]) and name in json.dumps(got), f"trellis: {name} is stored", json.dumps(got))

    def observe(self, package: Path, version: str) -> None:
        """What a person sees after going back over a changed database. Reports, never fails."""
        self.sh(f"sudo installer -pkg '{package}' -target /")
        log = Path.home() / "Library/Logs"
        self.sh(f"open -g '{TRELLIS.app}'")
        for _ in range(40):
            if self.version(TRELLIS):
                break
            time.sleep(1)
        print(f"SEEN  {version} over a database of schema {self.schema()}: runs={self.version(TRELLIS) or 'nothing'}")
        print("SEEN  processes:", self.sh("pgrep -lf 'trellisd|osascript' | cut -c1-900").stdout.strip() or "none")
        print("SEEN  log:", self.sh(f"find '{log}' '{TRELLIS.data}' -iname '*trellis*.log' -exec tail -4 {{}} +").stdout[-1800:])
        print("SEEN  files in the data folder:", self.sh(f"ls '{TRELLIS.data}'").stdout.split())
        if self.version(TRELLIS):
            print("SEEN  surveys:", json.dumps(self.ask("list"))[:900])
        self.sh("killall osascript")


def main() -> int:
    released, built, fixture = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
    package = {v: built / f"trellisd-{v}-darwin-arm64.pkg" for v in ("0.30.99", "0.99.0", "0.99.1")}
    work = Path(tempfile.mkdtemp())
    browser = prepare_browser(work)
    (browser / "trellis_mac.ts").write_bytes(Path(__file__).with_name("trellis_mac.ts").read_bytes())
    p = Proof({"trellis": (released, package["0.99.0"])}, browser)

    def cert(when: str) -> str:
        """The authority Trellis serves with and what the Mac trusts."""
        served = p.sh(f"openssl crl2pkcs7 -nocrl -certfile '{TRELLIS.data}/certs/'*.crt 2>/dev/null | openssl pkcs7 -print_certs | openssl x509 -noout -fingerprint -sha256").stdout.strip()[-20:]
        files = p.sh(f"cd '{TRELLIS.data}/certs' && shasum -a 256 * | cut -c1-12,65-").stdout.split("\n")
        trusted = p.sh("curl -sS -o /dev/null --max-time 5 https://localhost:8446/__version")
        print(f"SEEN  {when}: served ...{served}, files {files}, this Mac trusts it: {trusted.returncode == 0} {trusted.stderr.strip()}", flush=True)
        return "".join(files)

    def timed(package_: Path, what: str) -> None:
        start = time.time()
        p.install(TRELLIS, package_, what)
        print(f"SEEN  {what}: {time.time() - start:.0f} seconds", flush=True)
        print("SEEN  installer log:", p.sh("grep -iE 'trellis' /var/log/install.log | grep -iE 'certificate|password|trust|nobody|window' | tail -6 | cut -c1-500").stdout, flush=True)

    print("== a package over another one, as on a Mac with no other trusted certificate", flush=True)
    timed(released, "0.31.0 package")
    p.set_up(TRELLIS)
    one = cert("0.31.0")
    timed(package["0.99.0"], "0.99.0 package over it, password window not answered")
    two = cert("0.99.0")
    print("SEEN  the certificate changed:", one != two)

    print("== the same where macOS asks for no password", flush=True)
    p.trust_a_stand_in()
    timed(package["0.99.1"], "0.99.1 package over it, no window")
    three = cert("0.99.1")
    print("SEEN  the certificate changed:", two != three)
    p.uninstall(TRELLIS, purge=True)

    print("== the updates page", flush=True)
    p.install(TRELLIS, package["0.30.99"], "0.30.99 package")
    p.set_up_with_updates()
    got = p.ask("updates")
    print("SEEN ", json.dumps(got, indent=1, ensure_ascii=False))
    page = got.get("detail")
    p.check(isinstance(page, dict) and page["installButtons"] == 0 and "0.31.0" in page["heading"]
            and page["opens"].startswith("https://github.com/MustardSeedNetworks/trellis/releases/"),
            "trellis: the updates page names 0.31.0 and leads to its download, without an Install button", json.dumps(got))
    run = p.sh(f"'{TRELLIS.binary}' update 2>&1")
    print("SEEN  trellisd update:", run.returncode, run.stdout.strip())
    subprocess.run(f"cp {browser}/*.png /tmp/shots/", shell=True, check=False)
    return p.finish([])


sys.exit(main())
