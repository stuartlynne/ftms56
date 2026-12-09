"""Read-only trainer discovery in a bounded subprocess, outside the socket loop."""

import asyncio
import json
import os
import signal
import subprocess
import sys
import time


def collect(adapter="hci0", timeout=5, kind="trainers"):
    if kind == "controllers":
        from .controllers import discover as discover_play
        return asyncio.run(discover_play(timeout=timeout, adapter=adapter))
    from .avahi import discover
    devices, errors = [], []
    try:
        for row in ([] if kind in ("power", "hrm") else discover(timeout)):
            devices.append(dict(id=f"tcp:{row['address']}:{row['port']}", transport="tcp",
                                name=row["name"], address=row["address"], port=row["port"],
                                serial=row["txt"].get("serial-number"), available=True,
                                trainer_candidate=(not row["txt"].get("ble-service-uuids") or
                                                   "1826" in row["txt"]["ble-service-uuids"].lower() or
                                                   "kickr" in row["name"].lower())))
    except (OSError, RuntimeError, ValueError) as exc:
        errors.append(f"DIRCON discovery: {exc}")
    try:
        from importlib.metadata import version
        if int(version("bleak").split(".")[0]) < 3:
            raise RuntimeError("install the optional BLE dependencies with install.py --ble")
        from .ble import discover as discover_ble
        rows = asyncio.run(discover_ble(timeout, adapter, hrm_only=True)) if kind == "hrm" else (asyncio.run(discover_ble(timeout, adapter, power_only=True)) if kind == "power" else asyncio.run(discover_ble(timeout, adapter)))
        for row in rows:
            address = row["address"].upper()
            devices.append(dict(id=f"ble:{adapter}:{address}", transport="ble", name=row["name"] or address,
                                address=address, adapter=adapter, rssi=row["rssi"], available=True,
                                trainer_candidate=("00001826-0000-1000-8000-00805f9b34fb" in row.get("services", []) or
                                                   "kickr" in (row["name"] or "").lower())))
    except Exception as exc:
        errors.append(f"BLE discovery: {exc}")
    # Avahi may resolve the same endpoint on several interfaces.
    return dict(devices=list({d["id"]: d for d in devices}.values()), errors=errors)


class TrainerDiscovery:
    def __init__(self, kind="trainers"):
        self.kind = kind
        self.process = None
        self.buffer = bytearray()
        self.devices = []
        self.errors = []
        self.completed = False
        self.completed_at = None
        self.deadline = 0

    def start(self, adapter):
        if self.process:
            return
        self.buffer.clear()
        self.errors = []
        self.process = subprocess.Popen([sys.executable, "-m", "ftms56.discovery", adapter, self.kind],
                                        stdout=subprocess.PIPE, start_new_session=True)
        os.set_blocking(self.process.stdout.fileno(), False)
        self.deadline = time.monotonic() + 18

    def tick(self, now):
        if not self.process:
            return
        try:
            while True:
                data = os.read(self.process.stdout.fileno(), 16384)
                if not data:
                    break
                self.buffer.extend(data)
                if len(self.buffer) > 65536:
                    raise ValueError("discovery response exceeds size limit")
        except BlockingIOError:
            pass
        except ValueError as exc:
            self.errors = [str(exc)]
            self.close()
            self.completed_at = time.monotonic()
            self.completed = True
            return
        if self.process.poll() is None:
            if now >= self.deadline:
                self.errors = ["Trainer discovery timed out; try scanning again"]
                self.close()
                self.completed_at = time.monotonic()
                self.completed = True
            return
        try:
            if self.process.returncode:
                raise ValueError("trainer discovery process failed")
            result = json.loads(self.buffer)
            self.devices, self.errors = result["devices"], result["errors"]
        except (ValueError, KeyError, TypeError) as exc:
            self.errors = [f"Trainer discovery failed: {exc}"]
        finally:
            self.close()
            self.completed_at = time.monotonic()
            self.completed = True

    def close(self):
        if self.process:
            if self.process.poll() is None:
                os.killpg(self.process.pid, signal.SIGKILL)
                self.process.wait(timeout=1)
            self.process.stdout.close()
            self.process = None


if __name__ == "__main__":
    print(json.dumps(collect(sys.argv[1] if len(sys.argv) > 1 else "hci0", kind=sys.argv[2] if len(sys.argv)>2 else "trainers")))
