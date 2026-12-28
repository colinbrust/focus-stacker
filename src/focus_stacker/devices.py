"""Finding motors on USB serial adapters, and remembering which is the slider and which the rotator.

An assignment is saved with the adapter's USB serial number and the USB socket it was plugged
into, so it is found again when Linux numbers the adapters differently (/dev/ttyUSB0 and
/dev/ttyUSB1 can swap between boots). Only USB adapters are probed: the Pi's own serial pins
double as the Sony relay pins and must not be written to.
"""
import json
import os
import threading
from pathlib import Path

from serial import SerialException
from serial.tools import list_ports

from .motor import BadReplyError, Motor

DETECT_ADDRESSES = range(1, 5)


def usb_ports() -> list:
    return [p for p in list_ports.comports() if p.vid is not None]


def adapter(p) -> dict:
    return {"device": p.device, "description": p.description, "serial_number": p.serial_number,
            "location": p.location, "vid": p.vid, "pid": p.pid}


def find_adapter(saved: dict, ports: list) -> str | None:
    """The device path the saved adapter has now, or None if it isn't plugged in."""
    serial = saved.get("serial_number")
    if serial:
        same = [p for p in ports if p.serial_number == serial
                and (p.vid, p.pid) == (saved.get("vid"), saved.get("pid"))]
        if len(same) == 1:
            return same[0].device
        ports = same or ports  # adapters sharing a serial number: tell them apart by socket
    if saved.get("location"):
        same = [p for p in ports if p.location == saved["location"]]
        if len(same) == 1:
            return same[0].device
    same = [p for p in ports if p.device == saved.get("device")]
    return same[0].device if same else None


def probe(device: str, baud: int, chain: bool = False) -> list[dict]:
    """Motors answering on one port, by address. If none answers, a lone motor is given address 1,
    or a daisy chain is set up (addresses 1, 2, ... in chain order). chain: the port is known to
    have several motors."""
    found = _answering(device, baud)
    if found:
        return found
    m = Motor(device, baud, DETECT_ADDRESSES[0], f"{device} address {DETECT_ADDRESSES[0]}")
    try:
        m.connect(chain=chain)  # nothing answered, so this never renames a working motor
    except (BadReplyError, SerialException, OSError):
        pass
    finally:
        m.disconnect()
    return [f | {"readdressed": True} for f in _answering(device, baud)]


def _answering(device: str, baud: int) -> list[dict]:
    found = []
    for addr in DETECT_ADDRESSES:
        m = Motor(device, baud, addr, f"{device} address {addr}")
        try:
            m.connect(recover=False)
            found.append({"address": addr, "firmware": m.send("RSP", reply=True), "position": m.report_int("RP")})
        except (BadReplyError, SerialException, OSError):
            pass
        finally:
            m.disconnect()
    if len(found) == len(DETECT_ADDRESSES):  # a motor that answers to every address
        found = [found[0] | {"any_address": True}]
    return found


class DeviceStore:
    """devices.json: {"slider": {adapter..., "address": 1}, "rotator": {...}}."""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()

    def load(self) -> dict:
        with self.lock:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except FileNotFoundError:
                return {}
            except ValueError:
                return {}

    def save(self, data: dict):
        with self.lock:
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, self.path)
