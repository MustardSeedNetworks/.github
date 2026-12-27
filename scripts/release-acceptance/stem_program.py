#!/usr/bin/env python3
"""Has Stem save one of each of its files, or says what it has in them (saved_files.py)."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from product_program import Program, number, run

# A documentation address. Nothing answers there, and a run that failed is saved like any other.
PEER = "192.0.2.77"
SPEED = 321
SETTINGS = {"profile": "custom", "portFilter": 4321}
TESTS = [{"testType": "rfc2544_throughput"}]
DATA = Path("/var/lib/stem")
# Other than the saved ones, as a reflector that an update paused may have been started.
PAUSED = {"profile": "custom", "portFilter": 4322}


class Stem(Program):
    api = "api/v1/"

    def sign_in(self, username: str) -> None:
        self.headers["Authorization"] = "Bearer " + self.call("POST", "auth/login", {"username": username, "password": self.password})["token"]
        self.headers["X-Csrf-Token"] = self.call("GET", "auth/csrf-token")["token"]

    def confirmed(self, method: str, path: str, body: object) -> dict:
        """A call that Stem asks the password for. Each confirmation is good for one."""
        token = self.call("POST", "auth/step-up", {"password": self.password})["token"]
        return self.call(method, path, body, **{"X-Stem-Step-Up": token})

    def interface(self) -> str:
        """The one that has the computer's address."""
        return next(card["name"] for card in self.call("GET", "interfaces")
                    if card["state"] == "up" and card["ipv4"] and not card["ipv4"].startswith(("127.", "192.0.2.")))

    def save(self) -> None:
        port = self.interface()
        self.call("POST", "license/trial")  # Devices need it.
        self.call("POST", "interfaces/speed", {"name": port, "mbps": SPEED})
        self.confirmed("POST", "tokens", {"name": "kept", "scope": "read"})
        code = self.confirmed("POST", "reflector/pairing", {"host": PEER})["code"]
        device = self.call("POST", "devices", {"name": "kept", "address": PEER, "port": 3842})
        self.confirmed("PUT", f"devices/{device['id']}/pairing", {"code": code})
        if self.linux:
            self.confirmed("POST", "interfaces/approvals", {"name": port})
            self.call("POST", "reflector/config", SETTINGS)
            self.call("POST", "test/start", {"interface": port, "peer": PEER, "tests": TESTS})
            self.wait("the test does not end", lambda: self.call("GET", "stats")["testStatus"] not in ("starting", "running"))
            self.wait("the run is not saved", lambda: bool(self.call("GET", "runs")["runs"]), 10)
            self.call("POST", "campaigns", {"interface": port, "deviceIds": [device["id"]], "tests": TESTS})
            self.wait("the campaign does not end", lambda: self.call("GET", "campaigns")["campaigns"][0]["status"] == "completed")

    def files(self) -> dict[str, object]:
        """What Stem has in its files, by the names that a failure shows."""
        device = next((each for each in self.call("GET", "devices")["devices"] if each["name"] == "kept"), {})
        reflector, licensed = self.call("GET", "reflector/pairing"), self.call("GET", "license")
        found = {
            "the trial": licensed.get("expiresAt") or licensed.get("reason"),
            "the API token": next((token["id"] for token in self.call("GET", "tokens")["tokens"] if token["name"] == "kept"), None),
            "the device": device.get("address"),
            "the device's pairing": (device.get("pairing") or {}).get("fingerprint"),
            "the reflector's pairing": reflector.get("fingerprint"),
            "the link speed": next(((card.get("linkSpeed") or {}).get("mbps") for card in self.call("GET", "interfaces")
                                    if card["name"] == self.interface()), None),
        }
        if self.linux:
            settings = self.call("GET", "reflector/config")
            found["the reflector's settings"] = {name: settings.get(name) for name in SETTINGS}
            # The oldest: a reflector that ran since is in the list too.
            runs = self.call("GET", "runs")["runs"]
            found["the run"] = self.call("GET", f"runs/{runs[-1]['id']}")["id"] if runs else None
            campaigns = self.call("GET", "campaigns")["campaigns"]
            found["the campaign"] = self.call("GET", f"campaigns/{campaigns[-1]['id']}")["id"] if campaigns else None
        return found

    def formats(self) -> dict[str, int]:
        """Those in a folder of their own by its name, the others by theirs."""
        found: dict[str, int] = {}
        for path in DATA.rglob("*.json"):
            if (at := number(path)) is not None:
                kind = path.name if path.parent == DATA else path.parent.name
                found[kind] = max(at, found.get(kind, 0))
        return found

    def reflect(self) -> None:
        body = {"interface": self.interface(), "profile": PAUSED["profile"], "reflector": {"portFilter": PAUSED["portFilter"]}, "tests": [{"testType": "reflect"}]}
        self.call("POST", "test/start", body)
        self.wait("the reflector does not start", self.reflecting, 30)

    def reflecting(self) -> bool:
        return self.call("GET", "reflector/stats")["running"]

    def pause(self) -> None:
        """What an update writes before it stops the reflector (Stem's internal/api/reflector_update_pause.go).

        Only a release after this one can make Stem write it, so this does. The next real update is tested by reflect.
        """
        version = self.version()
        mark = DATA / "reflector-resume.json"
        mark.write_text(json.dumps({
            "format": 1, **PAUSED, "signatureFilter": None, "ouiFilter": "", "interface": self.interface(), "updateId": "gate",
            "from": version, "to": version, "pausedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}), encoding="utf-8")
        mark.chmod(0o600)
        os.chown(mark, DATA.stat().st_uid, DATA.stat().st_gid)


if __name__ == "__main__":
    run(Stem, "pause", "reflect")
