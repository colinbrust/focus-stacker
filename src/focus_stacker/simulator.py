"""Fake motor so the UI can be tested without hardware."""
import time

from .protocol import COUNTS_PER_REV, V_PER_RPM


SIM_STOPS = (-4000, 6000)  # hard stops of the simulated rail, in counts


class SimMotor:
    """Mimics the parts of serial.Serial that Motor uses."""

    def __init__(self, stops: tuple[int, int] | None = None):
        self.stops = stops
        self.pos = 0
        self.target = 0
        self.vel = 0
        self.mode = "P"
        self.on = True
        self.v = 0
        self.last = time.time()
        self.buf = b""

    def _tick(self):
        now = time.time()
        dt = now - self.last
        self.last = now
        step = abs(self.v) / V_PER_RPM / 60 * COUNTS_PER_REV * dt
        if not self.on:
            return
        if self.mode == "P" and self.pos != self.target:
            d = self.target - self.pos
            self.pos += max(-step, min(step, d)) if abs(d) > step else d
        elif self.mode == "V":
            self.pos += step * (1 if self.v >= 0 else -1) * (1 if self.vel else 0)
        if self.stops:  # the carriage stops here, though the motor keeps trying
            self.pos = max(self.stops[0], min(self.stops[1], self.pos))

    def write(self, data):
        self._tick()
        for c in data.decode(errors="ignore").replace("\r", " ").split():
            self._execute(c.strip("\x81"))

    def _execute(self, c):
        if c == "RP":
            self.buf += f"{int(self.pos)}\r".encode()
        elif c == "RW":
            busy = (self.mode == "P" and int(self.pos) != self.target) or (self.mode == "V" and self.vel)
            self.buf += f"{(1 if busy else 0) | (0 if self.on else 128)}\r".encode()
        elif c == "MP":
            self.mode = "P"
        elif c == "MV":
            self.mode = "V"
        elif c.startswith("V="):
            self.v = int(c[2:])
        elif c.startswith("P="):
            self.target = int(c[2:])
        elif c == "G":
            self.on = True
            self.vel = 1
        elif c in ("S", "X", "OFF"):
            self.target = int(self.pos)
            self.vel = 0
            self.on = c != "OFF"
        elif c == "Z":  # reset as if powered off and on: counts start again from 0 here
            shift = -self.pos
            self.pos = self.target = 0
            self.vel, self.mode, self.on = 0, "P", True
            if self.stops:
                self.stops = (self.stops[0] + shift, self.stops[1] + shift)
        elif c.startswith("O="):  # renumber: the current position becomes this
            shift = int(c[2:]) - self.pos
            self.pos += shift
            self.target += shift
            if self.stops:
                self.stops = (self.stops[0] + shift, self.stops[1] + shift)
        elif c == "RSP":
            self.buf += b"SIM/440C\r"

    def read(self, n=1):
        time.sleep(0.02)
        self._tick()
        out, self.buf = self.buf, b""
        return out

    @property
    def in_waiting(self):
        return len(self.buf)

    def reset_input_buffer(self):
        self.buf = b""

    def close(self):
        pass
