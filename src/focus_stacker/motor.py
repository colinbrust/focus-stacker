"""Serial connection to a SmartMotor. Motors on the same port share it (an RS-232 chain)."""
import threading
import time

import serial

from .simulator import SimMotor


class NotConnectedError(Exception):
    """A command was sent before connecting."""


class BadReplyError(Exception):
    """The motor's reply could not be parsed."""


_ports: dict[str, list] = {}   # port -> [Serial, lock, number of motors using it]
_ports_lock = threading.Lock()


class Motor:
    def __init__(self, port: str, baud: int, addr: int, name: str = "Motor",
                 sim_stops: tuple[int, int] | None = None):
        self.port = port
        self.baud = baud
        self.addr = addr
        self.name = name
        self.sim_stops = sim_stops  # hard stops of the simulated motor
        self.lock = threading.Lock()
        self.ser = None

    @property
    def connected(self) -> bool:
        return self.ser is not None

    def connect(self):
        if self.ser:
            return
        if self.port == "sim":
            self.ser, self.lock = SimMotor(stops=self.sim_stops), threading.Lock()
        else:
            with _ports_lock:
                entry = _ports.get(self.port)
                if entry is None:
                    entry = _ports[self.port] = [serial.Serial(self.port, self.baud, timeout=0.3),
                                                 threading.Lock(), 0]
                entry[2] += 1
                self.ser, self.lock = entry[0], entry[1]
        try:
            with self.lock:
                # Address the motor; Class 4 stays addressed until another address byte
                self.ser.write(bytes([128 + self.addr]))
            self.report_int("RP")
        except BadReplyError:
            self.disconnect()
            raise BadReplyError(f"{self.name}: no answer from address {self.addr} on {self.port}")
        except Exception:
            self.disconnect()
            raise

    def disconnect(self):
        ser, self.ser = self.ser, None
        if ser is None:
            return
        if self.port == "sim":
            ser.close()
            return
        with _ports_lock:
            entry = _ports.get(self.port)
            if entry and entry[0] is ser:
                entry[2] -= 1
                if entry[2] <= 0:
                    del _ports[self.port]
                    ser.close()
            else:
                ser.close()

    def send(self, cmds: str, reply: bool = False, until=None) -> str:
        """Send commands. With reply, read until the motor goes quiet, or until(text) is true."""
        ser = self.ser
        if not ser:
            raise NotConnectedError(f"{self.name} is not connected")
        with self.lock:
            ser.reset_input_buffer()
            ser.write(bytes([128 + self.addr]) + (cmds.strip() + "\r").encode("ascii"))
            if not reply:
                return ""
            out, end = b"", time.time() + 0.4
            while time.time() < end:
                chunk = ser.read(ser.in_waiting or 1)
                out += chunk
                if out.endswith(b"\r") and (not chunk or (until and until(_text(out)))):
                    break
            return _text(out)

    def report_int(self, cmd: str) -> int:
        # Return as soon as a number arrives, not after the read timeout: finding the
        # limits needs several readings within a tenth of a second
        txt = self.send(cmd, reply=True, until=lambda t: _last_int(t) is not None)
        value = _last_int(txt)
        if value is None:
            raise BadReplyError(f"{self.name}: bad reply to {cmd}: {txt!r}")
        return value


def _text(raw: bytes) -> str:
    return raw.decode(errors="ignore").replace("\x81", "").strip()


def _last_int(txt: str) -> int | None:
    for tok in reversed(txt.split()):
        try:
            return int(tok)
        except ValueError:
            continue
    return None
