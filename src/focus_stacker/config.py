"""Runtime configuration, read from environment variables."""
import os

PORT = os.environ.get("SM_PORT", "/dev/ttyUSB0")  # "sim" runs without hardware
BAUD = int(os.environ.get("SM_BAUD", "9600"))
ADDR = int(os.environ.get("SM_ADDR", "1"))
