"""Runtime configuration, read from environment variables."""
import os
from pathlib import Path


def _flag(name: str, default: bool) -> bool:
    return os.environ.get(name, "1" if default else "0").strip().lower() in ("1", "true", "yes", "on")


# Slider motor ("sim" runs without hardware)
PORT = os.environ.get("SM_PORT", "/dev/ttyUSB0")
BAUD = int(os.environ.get("SM_BAUD", "9600"))
ADDR = int(os.environ.get("SM_ADDR", "1"))

# Rotator motor: normally assigned to its adapter by Detect. Set SM_ROTATOR_PORT only to skip Detect
# (the same port as SM_PORT for a daisy chain). Unset, the rotator won't connect until it is assigned.
ROTATOR_PORT = os.environ.get("SM_ROTATOR_PORT", "sim" if PORT == "sim" else "")
ROTATOR_BAUD = int(os.environ.get("SM_ROTATOR_BAUD", str(BAUD)))
ROTATOR_ADDR = int(os.environ.get("SM_ROTATOR_ADDR", "2"))

PROGRAMS_FILE = Path(os.environ.get("SM_PROGRAMS", "programs.json"))
DEVICES_FILE = Path(os.environ.get("SM_DEVICES", "devices.json"))  # which adapter is which motor, set by Detect
SIMULATED = PORT == "sim"

# Camera lines. "dummy" only logs; "gpio" drives the Pi's pins (BCM numbers).
HARDWARE = os.environ.get("FS_HARDWARE", "dummy")
if HARDWARE not in ("dummy", "gpio"):
    raise ValueError(f"FS_HARDWARE must be dummy or gpio, not {HARDWARE!r}")

# Sony: the same intervalometer relays as photo-synthesizer's camera_1
SONY_FOCUS_GPIO = int(os.environ.get("FS_SONY_FOCUS_GPIO", "14"))
SONY_FOCUS_ACTIVE_HIGH = _flag("FS_SONY_FOCUS_ACTIVE_HIGH", False)
SONY_SHUTTER_GPIO = int(os.environ.get("FS_SONY_SHUTTER_GPIO", "15"))
SONY_SHUTTER_ACTIVE_HIGH = _flag("FS_SONY_SHUTTER_ACTIVE_HIGH", True)

# RED: one line into the camera's GPI, set to start and stop recording
RED_GPIO = int(os.environ.get("FS_RED_GPIO", "23"))
RED_ACTIVE_HIGH = _flag("FS_RED_ACTIVE_HIGH", True)
RED_TRIGGER = os.environ.get("FS_RED_TRIGGER", "toggle")  # toggle: a pulse starts or stops; hold: on while recording
if RED_TRIGGER not in ("toggle", "hold"):
    raise ValueError(f"FS_RED_TRIGGER must be toggle or hold, not {RED_TRIGGER!r}")
RED_PULSE_S = float(os.environ.get("FS_RED_PULSE_S", "0.2"))
# Optional: the camera's GPO set to Recording Indicator, read back on this pin to check each start and stop
_tally = os.environ.get("FS_RED_TALLY_GPIO", "").strip()
RED_TALLY_GPIO = int(_tally) if _tally else None
RED_TALLY_ACTIVE_HIGH = _flag("FS_RED_TALLY_ACTIVE_HIGH", True)
RED_TALLY_WAIT_S = float(os.environ.get("FS_RED_TALLY_WAIT_S", "1.5"))  # how long the camera gets to respond
