"""Serial connection to a SmartMotor. Motors on the same port share it (an RS-232 daisy chain).

On an RS-232 chain the Pi talks to the first motor, each motor passes what it receives on to the
next (once it has ECHO), and the last one talks back to the Pi. A motor has no address and no ECHO
after a power-up or reset (Z), so until the chain is set up again the Pi hears nothing at all.
"""
import logging
import threading
import time

import serial

from .simulator import SimMotor


class NotConnectedError(Exception):
    """A command was sent before connecting."""


class BadReplyError(Exception):
    """The motor's reply could not be parsed."""


log = logging.getLogger("focus_stacker.motor")
QUIET = {"RP", "RW", "RSP"}   # reports, sent many times a second: not logged

GLOBAL = 0                    # address byte 128 + 0 reaches every motor on the port
PROBE_ADDRESSES = range(1, 5)  # addresses checked before giving a motor its address back
BOOT_S = 1.5                   # time a motor takes to start again after Z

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

    def connect(self, recover: bool = True, chain: bool = False):
        """Open the port and check the motor answers. With recover, a motor that lost its address
        (a reset or power cycle clears it) gets it again: SADDR if it is alone on the port, or the
        whole chain is set up again if nothing on the port answers. chain: the port is known to
        have several motors, so never send a lone motor's SADDR."""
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
            try:
                self.report_int("RP")
            except BadReplyError:
                if not (recover and self.port != "sim" and self.recover_address(chain)):
                    raise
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

    def recover_address(self, chain: bool = False, setup_chain: bool = True) -> bool:
        """Give this motor its address again. False if another motor answers (a working chain
        without this address: leave it alone) or if it still doesn't answer.

        A lone motor without an address still answers commands sent to every motor, so it is just
        given its address. On a chain that isn't set up, nothing answers at all; then the chain is
        set up again from scratch (which resets every motor on it).
        """
        for a in PROBE_ADDRESSES:
            if a != self.addr and self._answers(a):
                return False
        if not chain and self._answers(GLOBAL):
            self.send(f"SADDR{self.addr}", addr=GLOBAL)
            time.sleep(0.05)
        elif setup_chain:
            self.setup_chain()
        return self._answers(self.addr)

    def claim_address(self, addr: int):
        """Give address addr to the first motor on the chain that has none, and turn its ECHO on.
        Motors that have an address sleep meanwhile, so the SADDR sent to every motor passes
        through them (they still echo) to the first one without. Harmless if none lacks one."""
        for a in PROBE_ADDRESSES:
            self.send("SLEEP", addr=a)
        self.send(f"SADDR{addr}", addr=GLOBAL)
        self.send("ECHO", addr=addr)
        self.send("WAKE", addr=GLOBAL)
        time.sleep(0.05)

    def setup_chain(self):
        """Reset every motor on the port and number them 1, 2, ... from the one the Pi talks to.

        The first Z reaches the first motor, and the ones after it only if they already echo. So
        ECHO is then sent to every motor once per possible motor (each one turns on the echo of
        the next), and a second Z reaches them all. Then each gets its address in chain order,
        which is the same after every power-up.
        """
        self.send("Z", addr=GLOBAL)
        time.sleep(BOOT_S)
        for _ in PROBE_ADDRESSES:
            self.send("ECHO", addr=GLOBAL)
            time.sleep(0.05)
        self.send("Z", addr=GLOBAL)
        time.sleep(BOOT_S)
        for a in PROBE_ADDRESSES:
            self.claim_address(a)

    def _answers(self, addr: int) -> bool:
        try:
            return _last_int(self.send("RP", reply=True, until=lambda t: _last_int(t) is not None,
                                       addr=addr)) is not None
        except NotConnectedError:
            return False

    def send(self, cmds: str, reply: bool = False, until=None, addr: int | None = None) -> str:
        """Send commands. With reply, read until the motor goes quiet, or until(text) is true."""
        ser = self.ser
        if not ser:
            raise NotConnectedError(f"{self.name} is not connected")
        if cmds.strip() not in QUIET:
            log.info("%s @%s: %s", self.name, self.addr if addr is None else addr, cmds.strip())
        with self.lock:
            ser.reset_input_buffer()
            ser.write(bytes([128 + (self.addr if addr is None else addr)]) + (cmds.strip() + "\r").encode("ascii"))
            if not reply:
                return ""
            out, end = b"", time.time() + 0.4
            while time.time() < end:
                chunk = ser.read(ser.in_waiting or 1)
                out += chunk
                if out.endswith(b"\r") and (not chunk or (until and until(_reply(out, cmds)))):
                    break
            return _reply(out, cmds)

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


def _reply(raw: bytes, cmds: str) -> str:
    """The reply without the copy of the command that motors with ECHO send back."""
    txt, cmd = _text(raw), cmds.strip()
    return txt[len(cmd):].strip() if cmd and txt.startswith(cmd) else txt


def _last_int(txt: str) -> int | None:
    for tok in reversed(txt.split()):
        try:
            return int(tok)
        except ValueError:
            continue
    return None
