#!/usr/bin/env python3
"""Has Trellis save one of each of its files, or says what it has in them (saved_files.py)."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import sqlite3
import struct
import subprocess
import tarfile
import tempfile
import zipfile
import zlib
from pathlib import Path

from product_program import Program, number, run

DATA = Path("/var/lib/trellis")
WIDTH, HEIGHT = 400, 300
START = 1_750_000_000_000
# Addresses for documentation. The first is heard everywhere, the second at one place, on 5 GHz.
NETWORKS = [("00:00:5E:00:53:01", "Kept", 6), ("00:00:5E:00:53:02", "Kept 5", 36)]
POINTS = [(60, 60, [-48, -61]), (200, 150, [-57]), (340, 240, [-72])]
# No runner has a Wi-Fi adapter, so Trellis cannot be asked to use one.
ADAPTER = "wlx00005e005303"
APPROVED = "capture-adapters"
SELECTED = "capture-adapter-selected"


def plan() -> bytes:
    """A white PNG."""
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    rows = (b"\0" + b"\xff" * WIDTH) * HEIGHT
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def varint(value: int) -> bytes:
    value &= (1 << 64) - 1  # dBm is negative
    out = bytearray()
    while value > 0x7F:
        out.append(value & 0x7F | 0x80)
        value >>= 7
    return bytes([*out, value])


def field(at: int, value: int | bytes) -> bytes:
    if isinstance(value, int):
        return varint(at << 3) + varint(value)
    return varint(at << 3 | 2) + varint(len(value)) + value


def archive() -> bytes:
    """A small AirMapper archive, by the field numbers that Trellis reads (core/survey/surveyresult.go)."""
    walk = b""
    for step, (x, y, heard) in enumerate(POINTS):
        when = START + step * 1000
        networks = b"".join(field(40, field(1, address.encode()) + field(3, name.encode()) + field(6, channel) + field(21, signal)
                                  + field(22, -95) + field(24, when))
                            for signal, (address, name, channel) in zip(heard, NETWORKS, strict=False))
        walk += field(40, field(10, x) + field(20, y) + field(30, when) + networks)
    about = {"floorPlanFilename": "plan.png", "floorPlanWidthPx": WIDTH, "floorPlanHeightPx": HEIGHT, "floorPlanScalePpf": 10,
             "apLocations": [{"x": 50, "y": 50, "label": "Kept:00005e-005301"}]}
    into = io.BytesIO()
    with zipfile.ZipFile(into, "w") as members:
        members.writestr("plan.png", plan())
        members.writestr("walk.serial", json.dumps(about))
        members.writestr("walk.SurveyResult", walk)
    return into.getvalue()


class Trellis(Program):
    def sign_in(self, username: str) -> None:
        signed_in = self.call("POST", "api/v1/auth/login", {"username": username, "password": self.password})
        self.headers["X-CSRF-Token"] = signed_in["csrfToken"]

    def ask(self, what: str, **body: object) -> dict:
        return self.call("POST", f"trellis.survey.v1.SurveyService/{what}", body, **{"Connect-Protocol-Version": "1"})

    def save(self) -> None:
        amp = base64.b64encode(archive()).decode()
        walks = []
        for name in ("kept", "kept as well"):
            survey = self.ask("ImportAirMapper", name=name, ampData=amp)["survey"]["id"]
            walks.append({"surveyId": survey, "floorId": self.ask("ListFloors", surveyId=survey)["floors"][0]["id"]})
        self.ask("SetThroughputTarget", surveyId=walks[0]["surveyId"], server="192.0.2.77", durationSec=7)
        added = {"surveyId": walks[0]["surveyId"], "floorId": self.ask("CreateFloor", surveyId=walks[0]["surveyId"], name="kept floor", level=3)["floor"]["id"]}
        self.ask("SetFloorPlan", **added, image=base64.b64encode(plan()).decode())
        self.ask("CalibrateFloorPlan", **added, x1=0, y1=0, x2=100, y2=0, metres=12.5)
        placement = {"x": 300, "y": 200, "label": "kept", "txPowerDbm": 17.5, "band": "5 GHz"}
        self.ask("CreateAPPlacement", **walks[0], placement=placement)
        self.ask("CreateCombinedMap", name="kept", walks=walks, mainFloorId=walks[0]["floorId"])
        if self.linux:
            self.choose_adapter()

    def choose_adapter(self) -> None:
        """Writes what Trellis does for an administrator who chooses an adapter (internal/captureadapter/store.go).

        The number is that of v1.0.0. Trellis cannot be asked for the file without an adapter, so
        a test in Trellis fails when it raises this number (internal/captureadapter/later_test.go).
        """
        owner = DATA.stat()
        for name, text in ((APPROVED, f"{ADAPTER} monitor\n"), (SELECTED, json.dumps({"format": 1, "name": ADAPTER, "mode": "monitor"}))):
            (DATA / name).write_text(text, encoding="utf-8")
            (DATA / name).chmod(0o600)
            os.chown(DATA / name, owner.st_uid, owner.st_gid)

    def adapter(self) -> object:
        """What Trellis reads in these files. Its page shows only an adapter that the computer has."""
        with tempfile.TemporaryDirectory() as folder:
            bundle = Path(folder) / "bundle.tar.gz"
            subprocess.run(["trellisd", "support-bundle", "-o", str(bundle)], check=True, capture_output=True, timeout=120)
            with tarfile.open(bundle) as members:
                name = next(name for name in members.getnames() if name.endswith("config.json"))
                config = json.load(members.extractfile(name))
        return {name: config.get(name) for name in ("approvedAdapters", "selectedAdapter")}

    def plan(self, floor: dict[str, str]) -> str:
        return hashlib.sha256(base64.b64decode(self.ask("GetFloorPlanImage", **floor)["image"])).hexdigest()

    def files(self) -> dict[str, object]:
        survey = next((each for each in self.ask("ListSurveys").get("surveys", []) if each["name"] == "kept"), None)
        if not survey:
            return {"the survey": None}
        floors = self.ask("ListFloors", surveyId=survey["id"])["floors"]
        floor, added = ({"surveyId": survey["id"], "floorId": next((each["id"] for each in floors if (each["name"] == "kept floor") == own), "")}
                        for own in (False, True))
        points = self.ask("ListSamples", surveyId=survey["id"])["samples"]
        times = [each.get("capturedAt") for each in points]
        combined = [each for each in self.ask("ListCombinedMaps").get("maps", []) if each["name"] == "kept"]
        found = {
            "the survey": [survey.get(name) for name in ("status", "sampleCount", "iperfServer", "testDurationSec")],
            "its floors": [[each.get(name) for name in ("name", "level", "sampleCount", "planWidth", "planHeight", "scaleM")] for each in floors],
            "the imported plan": self.plan(floor),
            "the uploaded plan": self.plan(added),
            "the points": [[each.get(name) for name in ("x", "y", "networkCount", "strongestDbm")] for each in points],
            # Those of the file, never the time of the import.
            "when the points were measured": times if times == [f"2025-06-15T15:06:{40 + step}Z" for step in range(len(POINTS))] else None,
            "the networks heard": self.ask("GetHeatmap", **floor, metric="rssi").get("accessPoints"),
            "the access points on the plan": [[each.get(name) for name in ("x", "y", "label", "bssid", "txPowerDbm", "band", "imported")]
                                              for each in self.ask("ListAPPlacements", **floor)["placements"]],
            "the combined map": [walk["surveyName"] for each in combined for walk in each["walks"]] or None,
        }
        if self.linux:
            found["the adapter choice"] = self.adapter()
        return found

    def formats(self) -> dict[str, int]:
        database = sqlite3.connect(f"file:{DATA}/surveys.db?mode=ro", uri=True)
        try:
            found = {"surveys.db": database.execute("SELECT max(version_id) FROM goose_db_version WHERE is_applied").fetchone()[0]}
        finally:
            database.close()
        return found | {path.name: at for path in DATA.iterdir() if path.is_file() and (at := number(path)) is not None}


if __name__ == "__main__":
    run(Trellis)
