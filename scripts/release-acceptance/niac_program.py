#!/usr/bin/env python3
"""Has NIAC save one of each of its files, or says what it has in them (saved_files.py)."""

from __future__ import annotations

import json
import re
import ssl
import subprocess
import urllib.request
from pathlib import Path

from product_program import Program, number, run

DATA = Path("/var/lib/niac/.niac")
CARD = "sim0"
SESSION = "kept"
SCENARIO = """devices:
  - name: kept-switch
    type: switch
    mac: 00:00:5e:00:53:01
    ips: [192.0.2.77]
"""
WALK = """.1.3.6.1.2.1.1.1.0 = STRING: "Kept switch"
.1.3.6.1.2.1.1.2.0 = OID: .1.3.6.1.4.1.32473.1
.1.3.6.1.2.1.1.5.0 = STRING: "kept-switch"
"""
PROFILE = {"role": "kept", "deviceType": "switch", "vendor": "Kept", "model": "K1", "platform": "Kept OS", "software": "1.0"}
PACKETS = 987_654_321
TOKENS = Path("/var/lib/niac/tokens.json")
# NIAC has no token file until its service is told of one.
SETTING = Path("/etc/systemd/system/niac.service.d/kept-tokens.conf")
SECRET = Path("/root/kept-token")


class Niac(Program):
    api = "api/v1/"
    step_up = "X-Niac-Step-Up"

    def sign_in(self, username: str) -> None:
        self.username = username
        self.call("POST", "auth/login", {"username": username, "password": self.password})
        self.headers["X-Csrf-Token"] = self.call("GET", "csrf-token")["token"]

    def save(self) -> None:
        self.call("PUT", "alerts", {"packetsThreshold": PACKETS, "webhookUrl": ""}, **{"If-Match": "*"})
        self.call("POST", "library/drafts", {"name": "kept", "content": SCENARIO})
        walk = self.call("POST", "walk/import", {"name": "kept.walk", "content": WALK})
        self.call("POST", "scenario/profiles/captured", PROFILE | {"walkName": walk["profile"]["walkName"]})
        if self.linux:
            self.give_token()
            subprocess.run(f"ip link show {CARD} || ip link add {CARD} type veth peer name sim1; ip link set {CARD} up; ip link set sim1 up",
                           shell=True, check=True, capture_output=True)
            self.confirmed("POST", "attachment-policies", {"interface": CARD, "mode": "direct"})
            self.start()
            self.rest()

    def give_token(self) -> None:
        SETTING.parent.mkdir(parents=True, exist_ok=True)
        SETTING.write_text(f"[Service]\nEnvironment=NIAC_API_TOKEN_FILE={TOKENS}\n", encoding="utf-8")
        said = subprocess.run(["niac", "token", "create", "--name", "kept", "--scope", "read-only", "--token-file", str(TOKENS)],
                              check=True, capture_output=True, text=True).stdout
        SECRET.touch(mode=0o600)
        SECRET.write_text(max(said.split(), key=len), encoding="utf-8")
        subprocess.run("systemctl daemon-reload && systemctl restart niac", shell=True, check=True)
        self.wait("NIAC does not answer after a restart", self.answers, 60)
        self.sign_in(self.username)

    def token_works(self) -> str:
        """Without the session of the one who is signed in."""
        ask = urllib.request.Request(f"{self.origin}/{self.api}history", headers={"Authorization": "Bearer " + SECRET.read_text(encoding="utf-8")})
        with urllib.request.urlopen(ask, timeout=30, context=ssl._create_unverified_context()) as answer:
            return f"answers {answer.status}"

    def pause(self) -> None:
        """A package or a restart ends the simulation without being asked, and the next start resumes it."""
        self.start()
        self.call("POST", f"sessions/{SESSION}/checkpoints", {"name": "kept"})

    def resumed(self) -> bool:
        return self.simulating() and "kept" in self.call("GET", f"sessions/{SESSION}/checkpoints")["checkpoints"]

    def start(self) -> None:
        self.call("POST", "simulation", {"sessionId": SESSION, "interface": CARD, "attachmentMode": "direct", "configData": SCENARIO})
        self.wait("the simulation does not start", self.simulating, 30)

    def rest(self) -> None:
        self.call("DELETE", f"sessions/{SESSION}", {})
        self.wait("the simulation does not end", lambda: not self.simulating(), 30)

    def simulating(self) -> bool:
        status = self.call("GET", "simulation")
        return any(each["sessionId"] == SESSION and each["running"] for each in status.get("sessions") or [])

    def files(self) -> dict[str, object]:
        profiles = self.call("GET", "scenario/profiles")["profiles"]
        found: dict[str, object] = {
            "the alerts": self.call("GET", "alerts")["packetsThreshold"],
            "the scenario": "kept-switch" in self.call("GET", "library/drafts/kept")["content"] or None,
            "the profile": next((each["model"] for each in profiles if each["role"] == PROFILE["role"]), None),
        }
        if self.linux:
            # The oldest: later ones are in the list too.
            runs = self.call("GET", "history")
            found["the run"] = {name: runs[-1][name] for name in ("id", "startedAt", "interface")} if runs else None
            found["the API token"] = self.token_works()
            found["the approved interface"] = next((each["mode"] for each in self.call("GET", "attachment-policies")["policies"] if each["interface"] == CARD), None)
        return found

    def formats(self) -> dict[str, int]:
        found: dict[str, int] = {}
        for path in DATA.rglob("*.json"):
            in_state = DATA / "state" in path.parents
            if (at := number(path, "schemaVersion" if in_state else "format")) is not None:
                kind = path.name if path.parent in (DATA, DATA / "state") else path.parent.name
                found[kind] = max(at, found.get(kind, 0))
        if self.linux and (at := number(TOKENS)) is not None:
            found["the API tokens"] = at
        # NIAC holds its database open, so only the number is read, wherever it is in there.
        if numbers := re.findall(rb'format\{\s*"format":\s*(\d+)', (DATA / "niac.db").read_bytes()):
            found["niac.db"] = max(map(int, numbers))
        return found


if __name__ == "__main__":
    run(Niac, "pause")
