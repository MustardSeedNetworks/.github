#!/usr/bin/env python3
"""Release acceptance on Windows (LS-ACCEPT, FR-ACCEPT): the published packages.

Installs, upgrades and removes the products' .msi files on this machine, and
checks what an operator meets on the way: the first-run setup, the Start-menu
shortcut, opening it again while the service runs, the certificate trust, the
app switcher, a service restart, and what an uninstall leaves.

    windows.py [--product seed ...] [--version seed=v0.305.0 ...] [--build seed=RUN_ID ...]

It changes the machine it runs on, so it refuses to run outside GitHub Actions
without --this-machine-is-disposable. Needs an elevated prompt, Node and a
signed-in gh. Nothing it prints holds a setup code or a password.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from common import (
    OTHER_NAME,
    REACHABLE,
    SETUP_LINK,
    SIBLINGS_TTL,
    Report,
    after_install,
    browser_result,
    by_hand,
    fetched_packages,
    fingerprint,
    is_version,
    kept_certificate,
    last_releases,
    packages_under_test,
    pairs,
    plain,
    prepare_browser,
    since,
    turned_down,
    version_in,
)
from saved_files import ACCOUNT, BACKUPS, IN_NO_BACKUP, KEEPS, NONE_LEFT, SavedFiles, again_checks, removed_checks, restored, restores, settings_checks


def program_hashes(program: bytes) -> list[str]:
    """What Windows can know an unsigned program by: SHA-1 and SHA-256 of the whole, and of its headers as a page of memory.

    Neither counts the checksum and the place of a signature. New-CIPolicyRule
    makes the same four, but reads every driver on the machine first.
    """
    options = struct.unpack_from("<I", program, 0x3C)[0] + 24
    if struct.unpack_from("<H", program, options)[0] != 0x20B:
        raise ValueError("not a 64-bit program")
    headers = struct.unpack_from("<I", program, options + 60)[0]
    checksum, signature = options + 64, options + 144
    whole = program[:checksum] + program[checksum + 4:signature] + program[signature + 8:]
    page = whole[:headers - 12] + bytes(4096 - headers)
    return [digest(part).hexdigest().upper() for part in (whole, page) for digest in (hashlib.sha1, hashlib.sha256)]


def deny(policy: str, hashes: list[str]) -> str:
    """A code integrity policy that allows everything, with a rule against one program."""
    rules, scenario, rest = re.split(r"(?=</FileRules>)|(?=<SigningScenario Value=\"12\")", policy)
    denied = "".join(f'<Deny ID="ID_DENY_NEW_{n}" FriendlyName="the new release" Hash="{digest}" />' for n, digest in enumerate(hashes))
    named = "".join(f'<FileRuleRef RuleID="ID_DENY_NEW_{n}" />' for n in range(len(hashes)))
    return rules + denied + scenario + rest.replace("</FileRulesRef>", f"{named}</FileRulesRef>", 1)


@dataclass(frozen=True)
class Product:
    name: str
    repo: str
    port: int
    title: str
    binary: str
    service: str
    data: str
    # A start by hand on the folder %DIR%, as lines of a command file.
    start: str


PROGRAMS = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
DATA = Path(os.environ.get("ProgramData", r"C:\ProgramData"))
PRODUCTS = [
    Product("seed", "seed", 8443, "Seed", r"Seed\seed.exe", "SeedNetworkDiagnostics", "Seed",
            r'"%PROGRAM%" serve --config "%DIR%\seed.json" --cert-dir "%DIR%\certs" --data-dir "%DIR%\data"'),
    Product("stem", "stem", 8444, "Stem", r"Stem\stem.exe", "Stem", "stem",
            "set STEM_DATA_DIR=%DIR%\nset STEM_TLS_CERTS_DIR=%DIR%\\certs\n\"%PROGRAM%\" web"),
    Product("niac", "niac-go", 8445, "NiAC", r"NiAC\niac.exe", "NiACSimulator", "NiAC",
            r'"%PROGRAM%" daemon --cert-dir "%DIR%\certs"'),
    Product("trellis", "trellis", 8446, "Trellis", r"Trellis\trellisd.exe", "Trellis", "Trellis",
            "set TRELLIS_DATA_DIR=%DIR%\\data\n\"%PROGRAM%\""),
]

# The name of this computer that Go programs ask for, ComputerNamePhysicalDnsHostname.
COMPUTER_NAME = """import ctypes
name = ctypes.create_unicode_buffer(256)
ctypes.windll.kernel32.GetComputerNameExW(5, name, ctypes.byref(ctypes.c_ulong(256)))
print(name.value)"""

# What an uninstall must give back.
SNAPSHOT = r"""
Get-ChildItem Cert:\LocalMachine\Root | ForEach-Object { "trusted $($_.Thumbprint) $($_.Subject)" }
Get-NetFirewallRule | Where-Object DisplayName -Match 'seed|stem |niac|trellis' | ForEach-Object { "firewall $($_.DisplayName)" }
Get-Service | Where-Object Name -Match 'seed|^stem$|niac|trellis' | ForEach-Object { "service $($_.Name)" }
Get-ScheduledTask | Where-Object TaskName -Match 'seed|stem update|niac|trellis' | ForEach-Object { "task $($_.TaskName)" }
Get-ItemProperty 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' | Where-Object DisplayName -In 'Seed','Stem','NiAC','NIAC','Trellis' |
  ForEach-Object { "installed $($_.DisplayName)" }
Get-ChildItem ([Environment]::GetFolderPath('CommonPrograms')) -Recurse -Filter *.lnk | Where-Object BaseName -In 'Seed','Stem','NiAC','Trellis' |
  ForEach-Object { "shortcut $($_.Name)" }
foreach ($name in 'Seed','Stem','NiAC','Trellis') {
  foreach ($root in $env:ProgramFiles, $env:ProgramData) { if (Test-Path "$root\$name") { "folder $root\$name" } }
  # With -Recurse, a folder that does not exist is a name to look for in the whole of Program Files.
  if (Test-Path "$env:ProgramFiles\$name") { Get-ChildItem "$env:ProgramFiles\$name" -Recurse -Force -File | ForEach-Object { "file $($_.FullName)" } }
}
"path $([Environment]::GetEnvironmentVariable('Path', 'Machine'))"
"""

# A start without settings: the command alone.
BARE = {"seed": "serve", "stem": "web", "niac": "daemon", "trellis": ""}

# Starts the product by hand beside its stopped service, as an administrator and as
# a user who is none, on folders that are and are not the service's.
BY_HAND = r"""
$ErrorActionPreference = 'Stop'
function Get-Tree { (Get-ChildItem $data -Recurse -Force | Sort-Object FullName | ForEach-Object {
  "$($_.FullName) $($_.Length) $([IO.File]::GetLastWriteTimeUtc($_.FullName).Ticks) $((Get-Acl -LiteralPath $_.FullName).Sddl)" }) -join "`n" }
$work = (New-Item -ItemType Directory (Join-Path $env:SystemDrive\ "by-hand-$([guid]::NewGuid().ToString('N').Substring(0, 8))")).FullName
$secret = [Convert]::ToBase64String([Security.Cryptography.RandomNumberGenerator]::GetBytes(24)) + 'aA1!'
$password = ConvertTo-SecureString $secret -AsPlainText -Force
$null = New-LocalUser ordinary -Password $password
Add-LocalGroupMember -SID S-1-5-32-545 -Member ordinary -ErrorAction SilentlyContinue
$ordinary = [pscredential]::new("$env:COMPUTERNAME\ordinary", $password)
# As C:\Users is: administrators own it, and everybody has a folder in it that nobody else but administrators can use.
icacls.exe $work /inheritance:r /grant '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' 'ordinary:RX' 'ordinary:(OI)(IO)RX' | Out-Null
$null = New-Item -ItemType Directory "$work\administrator", "$work\ordinary user"
icacls.exe "$work\ordinary user" /grant 'ordinary:(OI)(CI)F' | Out-Null
icacls.exe "$work\ordinary user" /setowner ordinary | Out-Null
Set-Content "$work\settings.cmd" "@echo off`nset PROGRAM=$program`nset DIR=%~1`n$start"
Set-Content "$work\bare.cmd" "@echo off`n`"$program`" $bare"
$null = New-Item -ItemType Junction "$work\junction" -Target $data
foreach ($path in $work, "$work\administrator", "$work\junction") { icacls.exe $path /setowner '*S-1-5-32-544' /L | Out-Null }
$short = Join-Path (New-Object -ComObject Scripting.FileSystemObject).GetFolder($env:ProgramData).ShortPath (Split-Path $data -Leaf)
if ($short -like "$env:ProgramData*") { throw 'this drive has no short names, so that case shows nothing' }
# The cases below say nothing about a folder that changes by itself.
$still = Get-Tree
Start-Sleep 5
if ((Get-Tree) -cne $still) { throw 'the data folder changes while nothing runs' }
$as = @{ administrator = @{}; 'ordinary user' = @{ Credential = $ordinary; LoadUserProfile = $true } }
try {
  foreach ($case in $cases) {
    $who, $folder = $case
    $file, $dir = switch ($folder) {
      'the default folder' { 'bare.cmd', '' }
      "the service's folder" { 'settings.cmd', $data }
      'a junction to it' { 'settings.cmd', "$work\junction" }
      'its short name' { 'settings.cmd', $short }
      'a folder of its own' { 'settings.cmd', "$work\$who\own" }
    }
    # Start-Process gives another user this one's environment, and with it this one's home. Administrators come first.
    if ($who -eq 'ordinary user') { foreach ($name in 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA') { Set-Item "env:$name" "$work\$who" } }
    if ($folder -eq 'a folder of its own') { $null = New-Item -ItemType Directory $dir; icacls.exe $dir /setowner ordinary | Out-Null }
    $before, $answers, $user = (Get-Tree), $false, $as[$who]
    $said = "$work\$who\said.txt"
    $run = Start-Process cmd.exe -ArgumentList '/c', "`"`"$work\$file`" `"$dir`" > `"$said`" 2>&1`"" -WorkingDirectory "$work\$who" -PassThru @user
    $null = $run.Handle
    foreach ($try in 1..30) {
      Start-Sleep 1
      try { $null = Invoke-WebRequest "https://localhost:$port/__version" -SkipCertificateCheck -SkipHttpErrorCheck -TimeoutSec 3; $answers = $true; break }
      catch { if ($run.HasExited) { break } }
    }
    $ended = $run.HasExited
    Get-Process ([IO.Path]::GetFileNameWithoutExtension($program)) -ErrorAction SilentlyContinue | Stop-Process -Force
    $null = $run.WaitForExit(20000)
    @{ who = $who; folder = $folder; answers = $answers; refused = $ended -and $run.ExitCode -ne 0; unchanged = (Get-Tree) -ceq $before
       said = "$(Get-Content $said -Tail 5)" } | ConvertTo-Json -Compress -EscapeHandling EscapeNonAscii
  }
} finally {
  [IO.Directory]::Delete("$work\junction")
  Remove-LocalUser ordinary
  Remove-Item $work -Recurse -Force
}
"""

# Who starts it, on which folder.
OWN_FOLDER = ("ordinary user", "a folder of its own")
SERVICE_FOLDER = [(who, folder) for who in ("administrator", "ordinary user")
                  for folder in ("the default folder", "the service's folder", "a junction to it", "its short name")]


def starts(product: Product, case: tuple[str, str]) -> bool:
    # Without settings, Stem keeps its files in the folder it is started from for a user who is no administrator.
    return case == OWN_FOLDER or product.name == "stem" and case == ("ordinary user", "the default folder")


def hand_start(product: Product, case: tuple[str, str]) -> str:
    begins = "starts, and the service's files stay unchanged," if starts(product, case) else "does not start"
    return f"by hand, beside the service, it {begins} for the {case[0]} on {case[1]}"


AFTER_HAND_START = "the service starts after that, with the same certificate"

BROWSERS = "'msedge.exe','chrome.exe','firefox.exe','iexplore.exe'"


class Acceptance(Report):
    def __init__(self, packages: dict[str, tuple[Path, ...]], browser: Path, others: set[str] | None = None):
        super().__init__("Windows", {name: tuple(map(version_in, each)) for name, each in packages.items()}, others)
        self.packages = packages
        self.browser_dir = browser
        self.usernames: dict[str, str] = {}
        self.logs = Path(tempfile.mkdtemp(prefix="acceptance-msi-"))

    def ps(self, script: str, timeout: int = 300) -> subprocess.CompletedProcess[str]:
        utf8 = "[Console]::OutputEncoding = [Text.Encoding]::UTF8\n"
        return subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", "-Command", utf8 + script],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False)

    def browser(self, product: Product, mode: str, **request: object) -> dict[str, object]:
        # Chromium reads the Windows trust store, so an untrusted certificate fails here.
        body = {"mode": mode, "product": product.name, "origin": f"https://localhost:{product.port}", "username": self.usernames.get(product.name, "admin"),
                "password": self.password, "ignoreCertificate": False, **request}
        return browser_result(subprocess.run(["node", "browser.ts"], cwd=self.browser_dir, input=json.dumps(body),
                                             capture_output=True, text=True, encoding="utf-8", timeout=400, check=False))

    def snapshot(self) -> set[str]:
        return set(self.ps(SNAPSHOT).stdout.splitlines())

    def version(self, product: Product) -> str:
        run = subprocess.run(["curl.exe", "-sk", "--max-time", "3", f"https://localhost:{product.port}/__version"],
                             capture_output=True, text=True, check=False)
        found = re.search(r'"version":\s*"([^"]*)"', run.stdout)
        return found.group(1) if found else ""

    def updating(self, product: Product) -> bool:
        # Its task can be made anew while it runs, so ask for the process; its file may be renamed by then.
        name = product.binary.rpartition("\\")[2]
        run = self.ps(f"$all = Get-CimInstance Win32_Process -Filter \"Name LIKE '{name}%'\" -ErrorAction Stop\n"
                      "$all | Where-Object { -not $_.CommandLine -or $_.CommandLine -match ' update --scheduled' } | ForEach-Object ProcessId")
        return run.returncode != 0 or bool(run.stdout.strip())

    def update_status(self, product: Product) -> str:
        """What the updater last said of itself. Seed and Trellis keep it in a folder of their data folder."""
        return "\n".join(path.read_text(encoding="utf-8") for path in (DATA / product.data).rglob("update-status.json"))

    def wait_up(self, product: Product) -> bool:
        for _ in range(90):
            if self.version(product):
                return True
            time.sleep(1)
        return False

    def pid(self, product: Product) -> str:
        return self.ps(f"(Get-CimInstance Win32_Service -Filter \"Name='{product.service}'\").ProcessId").stdout.strip()

    def msi(self, action: str, package: Path, *properties: str) -> tuple[bool, str]:
        log = self.logs / f"{package.stem}{action.replace('/', '-')}.log"
        run = subprocess.run(["msiexec.exe", action, str(package), *properties, "/qn", "/l*v", str(log)], check=False, timeout=900)
        tail = log.read_text(encoding="utf-16", errors="replace")[-1200:] if run.returncode and log.exists() else ""
        return run.returncode == 0, f"msiexec exited {run.returncode}\n{tail}"

    def install(self, product: Product, package: Path, what: str) -> None:
        ok, detail = self.msi("/i", package)
        self.check(ok, f"{product.name}: install the {what}", detail)
        self.check(self.wait_up(product), f"{product.name}: the {what} answers")

    def set_up(self, product: Product) -> None:
        run = subprocess.run([str(PROGRAMS / product.binary), "setup", "link", "--wait", "60s"], capture_output=True, text=True, check=False)
        links = re.findall(SETUP_LINK.format(port=product.port), run.stdout)
        if self.check(len(links) == 1, f"{product.name}: a default install offers one first-run link", (run.stdout + run.stderr)[-400:]):
            done = self.browser(product, "setup", link=links[0], updates="off")
            self.check(bool(done["ok"]), f"{product.name}: setup finishes with no certificate warning", json.dumps(done))
            self.usernames[product.name] = str(done.get("username", "admin"))

    def sign_in(self, product: Product, when: str) -> None:
        got = self.browser(product, "signin")
        self.check(bool(got["ok"]), f"{product.name}: sign-in works {when}", json.dumps(got))

    def open_shortcut(self, product: Product) -> str:
        """Runs the Start-menu shortcut; returns the page a browser was started with."""
        run = self.ps(rf"""
Get-CimInstance Win32_Process | Where-Object Name -In {BROWSERS} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}
$link = Get-ChildItem ([Environment]::GetFolderPath('CommonPrograms')) -Recurse -Filter '{product.title}.lnk'
if (-not $link) {{ 'no shortcut'; return }}
Start-Process -FilePath $link.FullName
foreach ($try in 1..60) {{
  $seen = Get-CimInstance Win32_Process | Where-Object {{ $_.Name -In {BROWSERS} -and $_.CommandLine -match 'https://localhost:\d+/' }}
  if ($seen) {{ [regex]::Match(@($seen)[0].CommandLine, 'https://localhost:\d+/').Value; return }}
  Start-Sleep -Seconds 1
}}
'no browser opened'
""")
        return run.stdout.strip() or run.stderr.strip()[-300:]

    def menu(self, product: Product) -> None:
        page, before = f"https://localhost:{product.port}/", self.pid(product)
        first, again = self.open_shortcut(product), self.open_shortcut(product)
        self.check(first == page, f"{product.name}: the Start-menu shortcut opens its page", first)
        self.check(again == page and self.pid(product) == before, f"{product.name}: opening it again reuses the running service",
                   f"{again}; {before} then {self.pid(product)}")

    def service(self, product: Product) -> None:
        mode = self.ps(f"(Get-CimInstance Win32_Service -Filter \"Name='{product.service}'\").StartMode").stdout.strip()
        self.check(mode == "Auto", f"{product.name}: the service starts with Windows", f"start mode {mode}")
        # A service that loses its port stops with an error. Windows restarts
        # that one only when this flag is set; without it, only a crash counts.
        flag = self.ps(f"sc.exe qfailureflag {product.service}").stdout
        self.check(bool(re.search(r"FAILURE_ACTIONS_ON_NONCRASH_FAILURES\s*:\s*TRUE", flag)),
                   f"{product.name}: Windows restarts it after it stops with an error", flag)

    def restart(self, product: Product) -> None:
        old = self.pid(product)
        begun = time.monotonic()
        # PowerShell warns on its output about a stop that takes more than two seconds.
        stopped = self.ps(f"Stop-Service {product.service} -ErrorAction Stop -WarningAction SilentlyContinue; (Get-Service {product.service}).Status")
        print(f"      {product.name} took {time.monotonic() - begun:.0f} seconds to stop", flush=True)
        self.check(stopped.stdout.strip() == "Stopped", f"{product.name}: the service stops", stopped.stdout + stopped.stderr)
        code = self.ps(f"(Get-CimInstance Win32_Service -Filter \"Name='{product.service}'\").ExitCode").stdout.strip()
        self.check(code == "0", f"{product.name}: it stops cleanly", f"exit code {code}")
        started = self.ps(f"Start-Service {product.service} -ErrorAction Stop")
        up = self.wait_up(product)
        self.check(up and self.pid(product) not in ("0", old), f"{product.name}: it is back after a restart", started.stderr)
        self.sign_in(product, "after a restart")

    def crash(self, product: Product) -> None:
        """Windows must bring back a service that died."""
        old = self.pid(product)
        self.ps(f"Stop-Process -Id {old} -Force")
        for _ in range(120):
            time.sleep(1)
            if self.pid(product) not in ("0", "", old):
                break
        self.check(self.wait_up(product) and self.pid(product) != old, f"{product.name}: Windows restarts it after a crash")

    def start_by_hand(self, product: Product) -> None:
        """A start by hand leaves the installed service's files alone, whoever starts it, and the service starts after it."""
        served, begun = fingerprint(product.port), time.monotonic()
        self.ps(f"Stop-Service {product.service} -ErrorAction Stop")
        cases = ", ".join(f"@('{who}', '{folder.replace(chr(39), chr(39) * 2)}')" for who, folder in (*SERVICE_FOLDER, OWN_FOLDER))
        run = self.ps(f"$program = '{PROGRAMS / product.binary}'; $data = '{DATA / product.data}'; $port = {product.port}; $bare = '{BARE[product.name]}'\n"
                      f"$cases = {cases}\n$start = @'\n{product.start}\n'@\n" + BY_HAND, timeout=600)
        for line in run.stdout.splitlines():
            if line.startswith("{"):
                got = json.loads(line)
                case = (got["who"], got["folder"])
                right = got["answers"] if starts(product, case) else got["refused"] and f"Start-Service {product.service}" in got["said"]
                self.check(right and got["unchanged"], f"{product.name}: {hand_start(product, case)}", line)
        started = self.ps(f"Start-Service {product.service} -ErrorAction Stop")
        up = started.returncode == 0 and self.wait_up(product)
        self.check(up and fingerprint(product.port) == served, f"{product.name}: {AFTER_HAND_START}", run.stderr[-1500:] + started.stderr)
        print(f"      {product.name} took {time.monotonic() - begun:.0f} seconds to be started by hand", flush=True)

    def listed(self, product: Product) -> set[str]:
        """The products its app switcher lists."""
        got = self.browser(product, "switcher")
        return self.read_switcher(product.name, got, {p.port: p.name for p in PRODUCTS})

    def uninstall(self, product: Product, package: Path, purge: bool) -> None:
        ok, detail = self.msi("/x", package, *(["PURGE=1"] if purge else []))
        self.check(ok, f"{product.name}: uninstall{' and delete the data' if purge else ''}", detail)
        kept = (DATA / product.data).exists()
        self.check(kept != purge, f"{product.name}: {'a purge removes' if purge else 'an uninstall keeps'} its data")

    def rename(self, name: str) -> str:
        """Gives this computer another name without the restart Windows asks for, and returns the one it had."""
        def current() -> str:
            return subprocess.run([sys.executable, "-c", COMPUTER_NAME], capture_output=True, text=True, check=True).stdout.strip()
        before = current()
        self.ps(rf"Set-ItemProperty HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters -Name Hostname -Value '{name}'")
        if current() != name:
            raise RuntimeError(f"this computer is still named {current()}")
        return before

    def reachable(self, product: Product) -> None:
        """Trellis opened to other computers needs a certificate for this computer's name. It makes one at its start, to be trusted once."""
        self.ps(rf"""Set-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\{product.service}' -Name Environment -Type MultiString -Value 'TRELLIS_ADDR=0.0.0.0:{product.port}'
Restart-Service {product.service}""")
        self.wait_up(product)
        trust = subprocess.run([str(PROGRAMS / product.binary), "install-ca"], capture_output=True, text=True, check=False)
        # The certificate names no list of revoked ones, which this curl asks for.
        run = subprocess.run(["curl.exe", "-sS", "--ssl-no-revoke", "-o", "NUL", "--max-time", "5", "--resolve", f"{OTHER_NAME}:{product.port}:127.0.0.1",
                              f"https://{OTHER_NAME}:{product.port}/__version"], capture_output=True, text=True, check=False)
        self.check(trust.returncode == 0 and run.returncode == 0, f"{product.name}: {REACHABLE}", trust.stdout + trust.stderr + run.stderr)

    def upgrade(self, products: list[Product]) -> None:
        for product, old in [(p, old) for p in products for old in (self.packages[p.name][0], *self.packages[p.name][2:])]:
            new, was, wanted = self.packages[product.name][1], version_in(old), self.versions[product.name][1]
            before = self.snapshot()
            self.install(product, old, "previous release")
            self.set_up(product)
            files = self.saved_files(product) if since(KEEPS, product.name, wanted) else None
            keeps = since(KEEPS, product.name, was)
            backup = self.logs / f"{product.name}-backup.tar.gz" if files and keeps and old == self.packages[product.name][0] else None
            if files and keeps:
                files.save()
            if backup:
                made = self.while_stopped(product, BACKUPS[product.name][0], backup)
                self.check(made.returncode == 0, f"{product.name}: {was} makes a backup", made.stdout[-1500:])
            certificate, name = fingerprint(product.port), self.rename(OTHER_NAME)
            self.install(product, new, "new release over it")
            self.kept_certificate(product.name, was, certificate, fingerprint(product.port))
            now = self.version(product)
            self.check(is_version(now, wanted), f"{product.name}: the upgrade from {was} runs {wanted}", f"{now or 'nothing'} runs")
            self.sign_in(product, "after the upgrade")
            if files and keeps:
                files.look(f"after the upgrade from {was}")
            elif files:
                files.save()
                self.ps(f"Restart-Service {product.service} -WarningAction SilentlyContinue")
                self.wait_up(product)
                files.look("after a restart")
                # Without these, Windows leaves a version that is there already as it is.
                ok, detail = self.msi("/i", new, "REINSTALL=ALL", "REINSTALLMODE=vamus")
                self.check(ok, f"{product.name}: install the new release over itself", detail)
                self.check(self.wait_up(product), f"{product.name}: the new release over itself answers")
                files.look("after it is installed again")
            if product.name == "trellis":
                self.reachable(product)
            self.rename(name)
            self.uninstall(product, new, purge=True)
            self.compare(before, self.snapshot(), f"{product.name}: after an upgrade and a purge")
            if files and backup:
                self.restore(product, new, files, was, backup)

    def while_stopped(self, product: Product, arguments: str, backup: Path) -> subprocess.CompletedProcess[str]:
        """Runs the program on the backup as an administrator does."""
        run = self.ps(f"Stop-Service {product.service} -WarningAction SilentlyContinue\n& '{PROGRAMS / product.binary}' "
                      + arguments.format(f"'{backup}'") + f" 2>&1 | Out-String\n$was = $LASTEXITCODE\nStart-Service {product.service} -WarningAction SilentlyContinue\nexit $was")
        self.wait_up(product)
        return run

    def restore(self, product: Product, new: Path, files: SavedFiles, old: str, backup: Path) -> None:
        """The new release restores the backup of the old one after the product was removed with all its data."""
        before = self.snapshot()
        self.check(not (DATA / product.data).exists(), f"{product.name}: {NONE_LEFT}")
        self.install(product, new, "new release without its data")
        if ACCOUNT in IN_NO_BACKUP[product.name]:
            self.set_up(product)
        run = self.while_stopped(product, BACKUPS[product.name][1], backup)
        self.check(run.returncode == 0, f"{product.name}: {restores(old)}", run.stdout[-1500:])
        files.look(restored(old), IN_NO_BACKUP[product.name])
        self.uninstall(product, new, purge=True)
        self.compare(before, self.snapshot(), f"{product.name}: after a restore and a purge")

    def saved_files(self, product: Product) -> SavedFiles:
        account = {"origin": f"https://localhost:{product.port}", "username": self.usernames.get(product.name, "admin"), "password": self.password}
        return SavedFiles.here(product.name, self.check, account)

    def service_errors(self, product: Product) -> str:
        """What Windows recorded about the service: the updater cannot say why it did not start."""
        return self.ps("Get-WinEvent -FilterHashtable @{LogName='Application','System'; Level=1,2,3; StartTime=(Get-Date).AddMinutes(-5)} "
                       f"-ErrorAction SilentlyContinue | Where-Object {{ $_.ProviderName -eq '{product.service}' -or $_.Message -match '{product.title}' }} | "
                       "Sort-Object TimeCreated | ForEach-Object { \"$($_.TimeCreated.ToString('HH:mm:ss')) $($_.ProviderName): $($_.Message) $($_.Properties.Value -join ' ')\" }").stdout[-3000:]

    def update_itself(self, product: Product, releases: Path, shell: str, manual: bool = False) -> None:
        """The previous release installs the new one with its own updater.

        Files that a command creates belong to another account in Git Bash than
        in PowerShell, so an update has to work from both, and from Settings.
        """
        before = self.snapshot()
        self.install(product, self.packages[product.name][0], "previous release")
        was, wanted = self.versions[product.name][:2]
        self.set_up(product)
        program = PROGRAMS / product.binary
        command = {"PowerShell": ["pwsh", "-NoProfile", "-Command", f"& '{program}' update --source '{releases}'; exit $LASTEXITCODE"],
                   "Git Bash": [str(PROGRAMS / "Git/bin/bash.exe"), "-c", f"'{program.as_posix()}' update --source '{releases}'"],
                   # Looks for releases there; the button installs one.
                   "Settings": [str(program), "update", "--mode", "check", "--source", str(releases)]}[shell]
        pid = self.pid(product)
        run = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1200, check=False)
        files = self.saved_files(product) if shell == "Settings" and settings_checks(product.name, was) else None
        if files:
            files.save()
        if shell == "Settings":
            pressed = self.browser(product, "update")
            self.check(bool(pressed["ok"]), f"{product.name}: Install can be pressed in Settings", json.dumps(pressed))
            late = after_install(lambda: self.version(product), lambda: self.updating(product), was) if pressed["ok"] else ""
            if late:
                run.returncode = 1
                run.stderr += f"\n{late}"
            # It ran as a scheduled task, so what it said is only here.
            with contextlib.suppress(OSError):
                run.stderr += "\n" + self.update_status(product)
        self.wait_up(product)
        now = self.version(product)
        if manual:
            self.turned_down(product.name, (run.returncode, run.stdout + run.stderr), (pid, self.pid(product)), now,
                             " ".join(str(path) for root in (PROGRAMS, DATA) for depth in (".*-update-*", "*/.*-update-*") for path in root.glob(depth)),
                             self.update_status(product))
        else:
            updated = run.returncode == 0 and is_version(now, wanted)
            self.check(updated, f"{product.name}: {was} updates itself to {wanted} from {shell}",
                       "" if updated else f"{now or 'nothing'} runs\n{(run.stdout + run.stderr)[-1500:]}{self.service_errors(product)}")
        self.sign_in(product, "after a refused update" if manual else "after it updated itself")
        if files:
            files.look("after an update from Settings")
        if not manual:
            # Files that only the account which updated can use show when the service opens them again.
            self.restart(product)
            if shell == "PowerShell":
                self.roll_back(product)
        # An updater that replaces the files alone leaves the previous .msi registered.
        code = self.ps(r"Get-ItemProperty 'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' | "
                                   f"Where-Object DisplayName -EQ '{product.title}' | ForEach-Object PSChildName").stdout.strip()
        self.uninstall(product, Path(code), purge=True)
        self.compare(before, self.snapshot(), f"{product.name}: after an update from {shell} and a purge")
        # The next install starts on a clean system again.
        shutil.rmtree((PROGRAMS / product.binary).parent, ignore_errors=True)

    def roll_back(self, product: Product) -> None:
        """The new release goes back by hand. No signed release is newer, so only here does its own updater replace anything."""
        was = self.versions[product.name][0]
        request = {"action": "rollback", "trigger": "request", "by": "admin", "version": plain(was)}
        # The updater looks for the request beside its status.
        status = next((DATA / product.data).rglob("update-status.json"), None)
        code, output = 1, "there is no update status"
        if status:
            request["requestedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            status.with_name("update-request.json").write_text(json.dumps(request), encoding="utf-8")
            run = subprocess.run([str(PROGRAMS / product.binary), "update", "--scheduled"], capture_output=True, text=True, encoding="utf-8",
                                 errors="replace", timeout=1200, check=False)
            code, output = run.returncode, run.stdout + run.stderr
        self.wait_up(product)
        now = self.version(product)
        back = code == 0 and is_version(now, was)
        self.check(back, f"{product.name}: an update is rolled back to {was}",
                   "" if back else f"the rollback exited {code}, {now or 'nothing'} runs\n{output[-1500:]}{self.service_errors(product)}")
        self.sign_in(product, "after an update was rolled back")
        self.restart(product)

    @contextlib.contextmanager
    def blocked(self, program: Path) -> Iterator[None]:
        """Windows does not run this program, known by its hash, wherever it is and whoever starts it."""
        policy = Path(tempfile.mkdtemp(prefix="blocked-"))
        allow = (Path(os.environ["SystemRoot"]) / "schemas/CodeIntegrity/ExamplePolicies/AllowAll.xml").read_text(encoding="utf-8-sig")
        (policy / "policy.xml").write_text(deny(allow, program_hashes(program.read_bytes())), encoding="utf-8")
        made = self.windows_powershell(f"""$xml = '{policy}\\policy.xml'
Set-CIPolicyIdInfo -FilePath $xml -PolicyName 'Release gate' -ResetPolicyID | Out-Null
Set-RuleOption -FilePath $xml -Option 3 -Delete  # audit only
Set-RuleOption -FilePath $xml -Option 11  # leave scripts alone
Set-RuleOption -FilePath $xml -Option 16  # no restart needed
$id = ([xml](Get-Content $xml)).SiPolicy.PolicyID
ConvertFrom-CIPolicy -XmlFilePath $xml -BinaryFilePath "{policy}\\$id.cip" | Out-Null
CiTool.exe --update-policy "{policy}\\$id.cip" -json | Out-Null
if ($LASTEXITCODE) {{ throw "CiTool exited $LASTEXITCODE" }}
$id""")
        if made.returncode:
            raise RuntimeError(f"no rule against {program}: {(made.stdout + made.stderr)[-1500:]}")
        try:
            yield
        finally:
            self.windows_powershell(f"CiTool.exe --remove-policy '{made.stdout.split()[-1]}' -json")

    def windows_powershell(self, script: str) -> subprocess.CompletedProcess[str]:
        """The ConfigCI module is there only, not in pwsh."""
        return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", "$ErrorActionPreference = 'Stop'\n" + script],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, check=False)

    def unpacked(self, product: Product, package: Path) -> Path:
        """The program that a package holds."""
        folder = Path(tempfile.mkdtemp(prefix="unpacked-"))
        subprocess.run(["msiexec.exe", "/a", str(package), "/qn", f"TARGETDIR={folder}"], check=True, timeout=600)
        return next(folder.rglob((PROGRAMS / product.binary).name))

    def unfinished(self) -> list[str]:
        """The folders of updates that were cut off and are not settled yet."""
        return [str(path.parent) for root in (PROGRAMS, DATA) for depth in (".*-update-*", "*/.*-update-*") for path in root.glob(f"{depth}/attempt.json")]

    def install_after_undo(self, product: Product, releases: Path) -> None:
        """The updater ends while it undoes the update, and an administrator installs the new release. That one stays, with what it saves."""
        new = self.packages[product.name][1]
        wanted = self.versions[product.name][1]
        program, output = str(PROGRAMS / product.binary), ""
        with self.blocked(self.unpacked(product, new)):
            run = subprocess.Popen([program, "update", "--source", str(releases)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True, encoding="utf-8", errors="replace")
            limit = threading.Timer(1200, run.kill)
            limit.start()
            for line in run.stdout or ():
                output += line
                if "rolling back" in line:
                    run.kill()
            run.wait(timeout=60)
            limit.cancel()
        began = "rolling back" in output
        unfinished = self.unfinished()
        ok, detail = self.msi("/i", new)
        self.wait_up(product)
        # A file of the person who runs this would keep the service from starting again.
        saved = DATA / product.data / "keep-me"
        saved.write_text(product.name, encoding="utf-8")
        self.ps(f"takeown /A /F '{saved}'")
        # The nightly run, what comes after a start of the computer, and a restart.
        for option in ("--scheduled", "--settle"):
            later = subprocess.run([program, "update", option], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1200, check=False)
            output += f"{later.stdout}{later.stderr}update {option} exited {later.returncode}\n"
        left = self.unfinished()
        self.ps(f"Restart-Service {product.service}")
        self.wait_up(product)
        now = self.version(product)
        kept = saved.exists() and saved.read_text(encoding="utf-8") == product.name
        self.check(run.returncode != 0 and began and bool(unfinished) and ok and not left and is_version(now, wanted) and kept,
                   f"{product.name}: {wanted} installed by hand after an undone update stays, with its data",
                   f"the update exited {run.returncode}{'' if began else ', or was ended after 20 minutes, without undoing anything,'} and left {unfinished or 'no mark'}, "
                   f"the later runs {'did not settle it' if left else 'settled it'}, "
                   f"{now or 'nothing'} runs, the file is {'there' if kept else 'gone'}\n"
                   f"{detail[-400:]}\n{output[-1800:]}{self.service_errors(product)}")
        self.sign_in(product, "after that install by hand")

    def undo(self, product: Product, releases: Path) -> None:
        """The previous release undoes an update that does not start. If it cannot, it leaves Windows broken, so this comes last."""
        old, new = self.packages[product.name][:2]
        self.install(product, old, "previous release")
        was, wanted = self.versions[product.name][:2]
        self.set_up(product)
        program = PROGRAMS / product.binary
        replacement = self.unpacked(product, new)
        if set(program_hashes(program.read_bytes())) & set(program_hashes(replacement.read_bytes())):
            raise RuntimeError(f"Windows cannot tell {was} from {wanted}")
        since = time.time()
        # The rule is there before the update begins, so the new release cannot answer even once.
        with self.blocked(replacement):
            run = subprocess.run([str(program), "update", "--source", str(releases)], capture_output=True, text=True, encoding="utf-8",
                                 errors="replace", timeout=1200, check=False)
        self.wait_up(product)
        now, output = self.version(product), (run.stdout + run.stderr)[-1500:]
        # 3077: a program was blocked. Windows starts services from services.exe.
        refused = self.ps(f"""Get-WinEvent -ErrorAction SilentlyContinue -FilterHashtable @{{
  LogName = 'Microsoft-Windows-CodeIntegrity/Operational'; Id = 3077; StartTime = [DateTimeOffset]::FromUnixTimeSeconds({int(since)}).LocalDateTime }} |
  Where-Object Message -Match 'services\\.exe\\).*{re.escape(program.name)}' | ForEach-Object Message""").stdout.strip()
        self.check(bool(refused), f"{product.name}: the update gets as far as starting {wanted}", f"Windows never tried to\n{output}")
        undone = run.returncode != 0 and is_version(now, was)
        self.check(undone, f"{product.name}: an update that does not start is undone, and {was} runs again",
                   "" if undone else f"the update exited {run.returncode}, {now or 'nothing'} runs\n{output}{self.service_errors(product)}")
        self.sign_in(product, "after an update that was undone")

    def clean_install(self, products: list[Product], under_release: set[str]) -> None:
        before = self.snapshot()
        for product in products:
            self.install(product, self.packages[product.name][1], "new release")
            self.set_up(product)
            self.menu(product)
        time.sleep(SIBLINGS_TTL)
        if len(products) > 1:
            self.switchers({p.name: self.listed(p) for p in products})
        for product in products:
            self.service(product)
            self.restart(product)
            self.crash(product)
            if product.name in under_release:
                self.start_by_hand(product)
        gone, kept = products[-1], products[:-1]
        self.uninstall(gone, self.packages[gone.name][1], purge=False)
        if len(kept) > 1:
            time.sleep(SIBLINGS_TTL)
            self.switchers({p.name: self.listed(p) for p in kept})
        for product in kept:
            self.uninstall(product, self.packages[product.name][1], purge=False)
        for product in products:
            shutil.rmtree(DATA / product.data, ignore_errors=True)
        self.compare(before, self.snapshot(), "After removing everything")


def required(products: list[Product], versions: dict[str, tuple[str, ...]], built: set[str], gate: bool, manual: bool = False) -> list[str]:
    """The checks a run must have made. Leaving one out of the script is then a failure, not a pass."""
    names = ["After removing everything, the system is as it was before the install"]
    restarted = ["the service stops", "it stops cleanly", "it is back after a restart", "sign-in works after a restart"]
    for product in products:
        old, new, *first = versions[product.name]
        set_up = ["a default install offers one first-run link", "setup finishes with no certificate warning"]
        previous = ["install the previous release", "the previous release answers", *set_up]
        purge = ["uninstall and delete the data", "a purge removes its data"]
        checks = ["install the new release", "the new release answers", *set_up, "the Start-menu shortcut opens its page",
                  "opening it again reuses the running service", "the service starts with Windows", "Windows restarts it after it stops with an error",
                  *restarted,
                  "Windows restarts it after a crash", "uninstall", "an uninstall keeps its data"]
        if gate or product.name in built:
            checks += [*(hand_start(product, case) for case in (*SERVICE_FOLDER, OWN_FOLDER)), AFTER_HAND_START]
        if len(products) > 1:
            checks.append("the app switcher opens")
        if product.name not in built:
            for start in (old, *first):
                checks += [*previous, "install the new release over it", "the new release over it answers", f"the upgrade from {start} runs {new}",
                           kept_certificate(start), *([REACHABLE] if product.name == "trellis" else []),
                           "sign-in works after the upgrade", *again_checks(product.name, start, new), *purge, "after an upgrade and a purge, the system is as it was before the install"]
            if restores_one := removed_checks(product.name, old):
                checks += [*restores_one, *purge, "after a restore and a purge, the system is as it was before the install"]
        if manual:
            checks += [*previous, turned_down(old, new), "sign-in works after a refused update", *purge,
                       "after an update from PowerShell and a purge, the system is as it was before the install"]
        elif gate:
            for shell in ("PowerShell", "Git Bash", "Settings"):
                checks += [*previous, f"{old} updates itself to {new} from {shell}", "sign-in works after it updated itself", *restarted, *purge,
                           f"after an update from {shell} and a purge, the system is as it was before the install"]
            checks += [*settings_checks(product.name, old), f"an update is rolled back to {old}", "sign-in works after an update was rolled back", *restarted,
                       "Install can be pressed in Settings", *previous, f"the update gets as far as starting {new}",
                       f"an update that does not start is undone, and {old} runs again", "sign-in works after an update that was undone",
                       f"{new} installed by hand after an undone update stays, with its data", "sign-in works after that install by hand"]
        names += [f"{product.name}: {check}" for check in checks]
    return names


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--product", action="append", choices=[p.name for p in PRODUCTS], help="only this product; repeat for more")
    parser.add_argument("--version", action="append", default=[], metavar="PRODUCT=TAG", help="test this release instead of the latest")
    parser.add_argument("--build", action="append", default=[], metavar="PRODUCT=RUN_ID",
                        help="test a clean install of the .msi this release dry run built")
    parser.add_argument("--releases", type=Path, metavar="DIR", help="test the release fetch.py put here, which holds one --product")
    parser.add_argument("--work", type=Path, default=Path(os.environ.get("RUNNER_TEMP", tempfile.gettempdir())) / "release-acceptance")
    parser.add_argument("--this-machine-is-disposable", action="store_true")
    args = parser.parse_args()
    if os.environ.get("GITHUB_ACTIONS") != "true" and not args.this_machine_is_disposable:
        parser.error("this installs and removes software on this machine; run it on a GitHub runner")

    products = [p for p in PRODUCTS if not args.product or p.name in args.product]
    if args.releases and len(products) != 1:
        parser.error("--releases needs one --product")
    chosen, builds = pairs(args.version), pairs(args.build)
    packages = {p.name: fetched_packages(p.name, args.releases, "*-windows-amd64.msi") for p in products} if args.releases else {p.name: packages_under_test(p.name, p.repo, last_releases(p.repo, chosen.get(p.name)), builds.get(p.name),
                                            "*-windows-amd64.msi", "*windows-msi", args.work) for p in products}
    others = {p.name for p in products} - builds.keys() if builds else set()
    run = Acceptance(packages, prepare_browser(args.work), others)
    manual = bool(args.releases) and by_hand(args.releases)
    # An .msi refuses to replace a newer version, and a dry run's sorts below every release.
    run.upgrade([p for p in products if p.name not in builds])
    if manual:
        run.update_itself(products[0], args.releases, "PowerShell", manual)
    elif args.releases:
        run.update_itself(products[0], args.releases, "PowerShell")
        run.update_itself(products[0], args.releases, "Git Bash")
        run.update_itself(products[0], args.releases, "Settings")
    # The published releases beside it may be older than what a start by hand has to leave alone.
    run.clean_install(products, {p.name for p in products} if args.releases else set(builds))
    if args.releases and not manual:
        run.undo(products[0], args.releases)
        run.install_after_undo(products[0], args.releases)
    return 1 if run.finish(required(products, run.versions, set(builds), bool(args.releases), manual)) else 0


if __name__ == "__main__":
    sys.exit(main())
