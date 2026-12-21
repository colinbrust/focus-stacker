"""Runtime configuration, read from environment variables."""
import os
from pathlib import Path

PORT = os.environ.get("SM_PORT", "/dev/ttyUSB0")  # "sim" runs without hardware
BAUD = int(os.environ.get("SM_BAUD", "9600"))
ADDR = int(os.environ.get("SM_ADDR", "1"))
PROGRAMS_FILE = Path(os.environ.get("SM_PROGRAMS", "programs.json"))
