"""Serial connection to the SmartMotor."""
import threading
import time

import serial

from .simulator import SimMotor


class NotConnectedError(Exception):
    """A command was sent before connecting."""


class BadReplyError(Exception):
    """The motor's reply could not be parsed."""


class Motor:
    def __init__(self, port: str, baud: int, addr: int):
        self.port = port
        self.baud = baud
        self.addr = addr
        self.lock = threading.Lock()
        self.ser = None

    @property
    def connected(self) -> bool:
        return self.ser is not None

    def connect(self):
        if self.ser:
            return
        if self.port == "sim":
            self.ser = SimMotor()
        else:
            self.ser = serial.Serial(self.port, self.baud, timeout=0.3)
        # Address the motor once; Class 4 stays addressed until another address byte
        self.ser.write(bytes([128 + self.addr]))

    def disconnect(self):
        if self.ser:
            self.ser.close()
        self.ser = None

    def send(self, cmds: str, reply: bool = False) -> str:
        if not self.ser:
            raise NotConnectedError("Not connected")
        with self.lock:
            self.ser.reset_input_buffer()
            self.ser.write(bytes([128 + self.addr]) + (cmds.strip() + "\r").encode("ascii"))
            if not reply:
                return ""
            out, end = b"", time.time() + 0.4
            while time.time() < end:
                chunk = self.ser.read(self.ser.in_waiting or 1)
                out += chunk
                if out.endswith(b"\r") and not chunk:
                    break
            return out.decode(errors="ignore").replace("\x81", "").strip()

    def report_int(self, cmd: str) -> int:
        txt = self.send(cmd, reply=True)
        for tok in reversed(txt.replace("\r", " ").split()):
            try:
                return int(tok)
            except ValueError:
                continue
        raise BadReplyError(f"Bad reply to {cmd}: {txt!r}")
