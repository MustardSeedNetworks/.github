"""Runs beside Stem, and talks to it as its page does. Reads {"password", "do"} from stdin.

Codes and tokens go into files that only root can read, never into what it prints.
"""
import hashlib
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

DATA, KEPT = Path("/var/lib/stem"), Path("/root/token")
asked = json.load(sys.stdin)
bearer = csrf = ""


def call(method: str, path: str, body: object = None, step_up: bool = False, token: str = "") -> tuple[int, dict]:
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {token or bearer}"}
    if not token:
        headers["X-CSRF-Token"] = csrf
    if step_up:
        headers["X-Stem-Step-Up"] = call("POST", "/auth/step-up", {"password": asked["password"]})[1].get("token", "")
    request = urllib.request.Request("https://localhost:8444/api/v1" + path, method=method, headers=headers, data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(request, timeout=30, context=ssl._create_unverified_context()) as answer:  # noqa: S323 - its certificate is its own
            return answer.status, json.loads(answer.read() or b"{}")
    except urllib.error.HTTPError as error:
        said = error.read().decode(errors="replace")
        try:
            return error.code, json.loads(said)
        except ValueError:
            return error.code, {"message": said[:200]}


def tell(what: str, answer: tuple[int, dict]) -> dict:
    status, said = answer
    print(f"{what}: {status} {said.get('message', '')} {said.get('hint', '') if status >= 400 else ''}".rstrip())
    return said


def secret(path: Path, text: str) -> None:
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as file:
        file.write(text)


def fill() -> None:
    """Leaves one of everything that Stem keeps."""
    tell("trial", call("POST", "/license/trial", {}))
    tell("approve eth1", call("POST", "/interfaces/approvals", {"name": "eth1"}, step_up=True))
    device = tell("device", call("POST", "/devices", {"name": "far end", "address": "10.99.0.2"}))
    tell("a second device", call("POST", "/devices", {"name": "this one", "address": "10.99.0.1"}))
    made = tell("token", call("POST", "/tokens", {"name": "kept", "scope": "read"}, step_up=True))
    secret(KEPT, made.get("secret", ""))
    tell("link speed", call("POST", "/interfaces/speed", {"name": "eth1", "mbps": 1000}))
    plan = {"interface": "eth1", "tests": [{"testType": "rfc2544_throughput", "config": {"rfc2544": {"frameSizes": [512], "duration": 2}}}]}
    tell("test", call("POST", "/test/start", plan | {"peer": "10.99.0.2"}))
    status = ""
    for _ in range(60):
        time.sleep(2)
        status = call("GET", "/stats")[1].get("testStatus", "")
        if status not in ("starting", "running"):
            break
    print(f"the test ended: {status}")
    later = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 30 * 86400))
    tell("campaign", call("POST", "/campaigns", plan | {"deviceIds": [device.get("id", (device.get("device") or {}).get("id", ""))], "startAt": later}))
    reflector()


def reflector() -> None:
    tell("reflector role", call("POST", "/mode", {"mode": "reflector"}))
    tell("reflector at boot", call("POST", "/reflector/autostart", {"enabled": True, "interface": "eth1", "profile": "all"}))
    code = tell("pairing code", call("POST", "/reflector/pairing", {"host": "10.99.0.1"}, step_up=True)).get("code", "")
    devices = call("GET", "/devices")[1].get("devices") or []
    ident = next((d["id"] for d in devices if d.get("address") == "10.99.0.1"), "")
    tell("pair a device", call("PUT", f"/devices/{ident}/pairing", {"code": code}, step_up=True))


def look() -> None:
    get = {name: call("GET", path) for name, path in (("devices", "/devices"), ("tokens", "/tokens"), ("runs", "/runs"), ("campaigns", "/campaigns"),
           ("pairing", "/reflector/pairing"), ("reflector", "/reflector/config"), ("license", "/license"), ("stats", "/stats"), ("interfaces", "/interfaces"), ("mode", "/mode"),
           ("update", "/update"))}
    if get["tokens"][0] == 403:
        get["tokens"] = call("GET", "/tokens", step_up=True)
    said = {name: answer[1] for name, answer in get.items()}
    print("answers:", {name: answer[0] for name, answer in get.items()})
    print("devices:", [f"{d['name']} {d['address']}{' paired' if d.get('pairing') else ''}" for d in said["devices"].get("devices") or []])
    print("tokens:", [f"{t['name']} {t.get('scope')}" for t in said["tokens"].get("tokens") or []], "| the old token gets", call("GET", "/stats", token=KEPT.read_text())[0])
    print("runs:", [f"{r.get('testType')} {r.get('status')} {r.get('verdict', '')}".strip() for r in said["runs"].get("runs") or []],
          {k: v for k, v in said["runs"].items() if k not in ("runs", "limit")})
    print("campaigns:", [c.get("status") or c.get("state") for c in said["campaigns"].get("campaigns") or []],
          {k: v for k, v in said["campaigns"].items() if k not in ("campaigns", "limit")})
    print("reflector paired:", said["pairing"].get("paired"), {k: v for k, v in said["pairing"].items() if k in ("damaged", "refused", "unusable", "message", "hint")})
    print("reflector settings:", said["reflector"], "| mode", said["mode"].get("mode"), "| now", said["stats"].get("testStatus"), said["stats"].get("testType"))
    found = said["interfaces"].get("interfaces") or []
    print("eth1:", {k: v for i in found if i.get("name") == "eth1" for k, v in i.items() if "peed" in k or "approv" in k.lower()})
    print("license:", {k: v for k, v in said["license"].items() if k in ("tier", "tierName", "status", "state", "valid", "isTrial", "trial", "daysRemaining", "message", "hint", "reason")})
    print("update:", json.dumps({k: v for k, v in said["update"].items() if k in ("lastAttempt", "undone", "runActive", "unfinished", "requestPending")})[:900])


def files() -> None:
    """Every file with its owner, mode and a digest, to compare."""
    for path in sorted(p for p in DATA.rglob("*") if p.is_file()):
        kind = path.stat()
        print(f"{path.relative_to(DATA)} {kind.st_uid} {kind.st_mode & 0o777:o} {hashlib.sha256(path.read_bytes()).hexdigest()[:12]}")


if asked["do"] == "files":
    files()
else:
    status, said = call("POST", "/auth/login", {"username": asked["username"], "password": asked["password"]})
    bearer = said.get("token", "")
    print("sign-in:", status, said.get("message", ""))
    if status == 200:
        got = call("GET", "/auth/csrf-token")[1]
        csrf = got.get("csrfToken") or got.get("token") or ""
        {"fill": fill, "look": look, "again": reflector, "trial": lambda: tell("trial", call("POST", "/license/trial", {}))}[asked["do"]]()
