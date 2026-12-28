#!/usr/bin/env python3
"""Has Seed save one of each of its files, or says what it has in them (saved_files.py)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import sqlite3
import struct
import time
from pathlib import Path

from product_program import Program, number, run

DATA = Path("/var/lib/seed")
SETTINGS = Path("/etc/seed/seed.json")
# Addresses for documentation. Nothing answers there.
TARGET = "192.0.2.77"
DEVICE = "00:00:5e:00:53:01"
IDENTITY = {"name": "kept", "location": "kept as well"}
# Seed's own account of the same name signs in with a second factor, whose secret only credential.key opens.
SECOND = Path.home() / ".kept-seed-account"
CODE_SECONDS = 30
IMAGE = "kept.bin"
RESULT = {
    "id": "00000000-0000-4000-8000-000000000077", "interface": "kept0", "jackLabel": "kept", "assetTag": "K-1", "verdict": "pass",
    "startedAt": "2025-06-15T15:06:40Z", "durationMs": 1234,
    "stages": [{"stage": "link", "outcome": "pass", "reason": "ok", "durationMs": 1234, "readings": [{"label": "speed", "value": "1000"}]}],
}
RULE = {"name": "kept", "enabled": True, "matchKind": "syslog-udp", "matchSeverity": "critical", "alertType": "system", "alertSeverity": "critical",
        "alertTitle": "kept", "alertMessage": "kept"}


def code(secret: str, at: int) -> str:
    """The six digits that an authenticator app shows (RFC 6238)."""
    digest = hmac.new(base64.b32decode(secret + "=" * (-len(secret) % 8)), struct.pack(">Q", at), hashlib.sha1).digest()
    start = digest[-1] & 15
    return f"{(struct.unpack('>I', digest[start:start + 4])[0] & 0x7FFFFFFF) % 1_000_000:06}"


class Seed(Program):
    api = "api/v1/"
    step_up = "X-Seed-Step-Up"

    def sign_in(self, username: str) -> None:
        self.username = username
        answer = self.call("POST", "auth/login", {"username": username, "password": self.password})
        if answer.get("mfaRequired"):
            self.call("POST", "auth/login/totp", {"mfaToken": answer["mfaToken"], "code": self.next_code()})
        self.headers["X-CSRF-Token"] = self.call("GET", "auth/csrf")["token"]

    def next_code(self) -> str:
        """Seed takes each code once, so this waits for one that it has not seen."""
        second = json.loads(SECOND.read_text(encoding="utf-8"))
        while (at := int(time.time()) // CODE_SECONDS) <= second["used"]:
            time.sleep(1)
        self.keep_second(second["secret"], at)
        return code(second["secret"], at)

    def keep_second(self, secret: str, used: int) -> None:
        SECOND.touch(mode=0o600)
        SECOND.write_text(json.dumps({"secret": secret, "used": used}), encoding="utf-8")

    def save(self) -> None:
        self.start_trial()
        self.confirmed("POST", "tokens", {"name": "kept", "scope": "viewer"})
        self.confirmed("POST", "users", {"username": "kept", "password": self.password, "role": "viewer"})
        self.add_second_factor()
        self.call("PUT", "settings", {"identity": IDENTITY})
        self.call("POST", "profiles", {"name": "kept", "description": "kept as well", "config": {}})
        self.call("PUT", "users/me/dashboard", {"widgets": ["kept", "keptToo"]})
        target = self.call("POST", "polling-targets", {"name": "kept", "ipAddress": TARGET, "enabled": False})["id"]
        self.call("POST", "device-groups", {"name": "kept", "members": [target]})
        self.call("POST", "alert-rules", RULE)
        self.call("PUT", f"security/devices/{DEVICE}/authorization", {"class": "authorized"})
        self.call("POST", "autotest/results/import", RESULT)
        # call sends JSON, so the image is that of its content.
        digest = hashlib.sha256(json.dumps(IMAGE).encode()).hexdigest()
        self.call("POST", f"device-images?name={IMAGE}&platform=cisco-ios&hash={digest}", IMAGE)
        report = self.call("POST", "reports/generate", {"type": "inventory", "format": "json", "language": "en"})["id"]
        self.wait("the report is not written", lambda: self.call("GET", f"reports/{report}")["status"] == "complete", 60)
        self.call("POST", "config/backup")

    def start_trial(self) -> None:
        """A second account, tokens, images and reports need it. Seed uses it from its next start, which ends the session."""
        self.call("POST", "license/trial")
        before = self.confirmed("POST", "service/restart", {})["startedAt"]
        self.wait("Seed does not start again", lambda: self.started() not in ("", before), 60)
        self.headers.pop("X-CSRF-Token")
        self.sign_in(self.username)

    def started(self) -> str:
        """When Seed started, if it answers."""
        try:
            with self.browser.open(f"{self.origin}/__version", timeout=30) as answer:
                return json.load(answer)["startedAt"]
        except OSError:
            return ""

    def second(self) -> Seed:
        """Signed in as the second account."""
        return Seed({"origin": self.origin, "linux": self.linux, "username": "kept", "password": self.password})

    def add_second_factor(self) -> None:
        second = self.second()
        secret, now = second.confirmed("POST", "auth/totp/setup", {})["secret"], int(time.time()) // CODE_SECONDS
        second.call("POST", "auth/totp/verify", {"code": code(secret, now)})
        self.keep_second(secret, now)

    def files(self) -> dict[str, object]:
        def named(path: str, within: str) -> dict:
            return next((each for each in self.call("GET", path).get(within) or [] if each["name"] == "kept"), {})

        license_now = self.call("GET", "license")
        profile, target, rule = named("profiles", "profiles"), named("polling-targets", "targets"), named("alert-rules", "rules")
        second = self.second().call("GET", "users/me")
        found = {
            "the trial": license_now["isTrialMode"] or None,
            "the API token": next((token["id"] for token in self.call("GET", "tokens") if token["name"] == "kept"), None),
            "the second account and its second factor": [second.get(name) for name in ("username", "role")],
            "the settings": self.call("GET", "settings")["identity"],
            "the profile": [profile.get(name) for name in ("id", "description")],
            "the dashboard": self.call("GET", "users/me/dashboard")["widgets"],
            "the polled device": [target.get(name) for name in ("id", "ipAddress", "enabled")],
            "the group": named("device-groups", "groups").get("members"),
            "the alert rule": {name: rule.get(name) for name in RULE},
            "the authorized device": [each["class"] for each in self.call("GET", "security/devices/authorizations")["authorizations"]
                                      if each["mac"].lower() == DEVICE],
            "the result": self.call("GET", f"autotest/results/{RESULT['id']}"),
            "the copy of the settings": [each["name"] for each in self.call("GET", "config/backups")["backups"]][-1:],
        }
        if license_now["tier"] != "Free":
            found["the image"] = [[each[name] for name in ("name", "sha256")] for each in self.call("GET", "device-images")["images"]]
            found["the report"] = [self.call("GET", f"reports/{each['id']}/download") for each in self.call("GET", "reports")["reports"]]
        return found

    def formats(self) -> dict[str, int]:
        database = sqlite3.connect(f"file:{next(DATA.rglob('seed.db'))}?mode=ro", uri=True)
        try:
            found = {"seed.db": database.execute("SELECT max(version_id) FROM goose_db_version WHERE is_applied").fetchone()[0]}
        finally:
            database.close()
        if (at := number(SETTINGS, "version")) is not None:
            found[SETTINGS.name] = at
        for folder in (DATA, SETTINGS.parent):
            found |= {path.name: at for path in folder.iterdir() if path.is_file() and (at := number(path)) is not None}
        return found


if __name__ == "__main__":
    run(Seed)
