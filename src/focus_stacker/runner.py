"""Runs a saved program in the background.

Each run goes to the start position, then to the stop position. A program ends itself on
any motor fault and never sends another move afterwards: on this firmware a G clears a
position-error fault and powers the motor again, so a retry would push on an obstruction.
"""
import threading
import time
from contextlib import contextmanager

from .motor import BadReplyError, Motor
from .protocol import COUNTS_PER_REV, decode_status, velocity_accel
from .schemas import Program

FAULTS = ("Excessive Position Error", "Excessive Temperature", "Motor (Drive) Off")
POLL_S = 0.1
TOLERANCE = 50        # counts from the target that still count as arrived
SETTLE_S = 2.0        # time allowed to close in on the target once the move has ended
MAX_BAD_REPLIES = 3   # consecutive garbled replies before giving up


class ProgramRunningError(Exception):
    """The request conflicts with the running program."""


class ProgramRejectedError(Exception):
    """The program cannot run with the current settings."""


class _Cancelled(Exception):
    pass


class _MotorFault(Exception):
    pass


def move_seconds(counts: int, rpm: float, accel: float) -> float:
    """Upper estimate of the time a move takes."""
    rev_per_s = rpm / 60
    return abs(counts) / COUNTS_PER_REV / rev_per_s + rev_per_s / accel


class ProgramRunner:
    def __init__(self, motor: Motor, settings: dict):
        self.motor = motor
        self.settings = settings
        self.lock = threading.Lock()  # held while sending a move, so a stop can't be overtaken
        self.cancelled = threading.Event()
        self.program: Program | None = None
        self.state = "idle"  # idle, running, finished, stopped, error
        self.phase = ""
        self.message = ""
        self.runs = 0
        self.started = self.ended = self.next_at = 0.0

    @property
    def running(self) -> bool:
        return self.state == "running"

    def status(self) -> dict:
        now = time.monotonic() if self.running else self.ended
        return {"name": self.program.name if self.program else None, "state": self.state,
                "phase": self.phase, "message": self.message, "runs": self.runs,
                "elapsed_s": round(now - self.started, 1),
                "next_run_in_s": round(max(0.0, self.next_at - (now - self.started)), 1)
                if self.phase == "waiting" else None}

    @contextmanager
    def manual_control(self):
        """Hold off program starts while a manual command is sent; refuse if one is running."""
        with self.lock:
            if self.running:
                raise ProgramRunningError(f"Program {self.program.name!r} is running. Stop it first.")
            yield

    def start(self, program: Program):
        with self.manual_control():
            self._check_limits(program)
            self.motor.report_int("RP")  # fail here, not in the background, if the motor is not answering
            self.program, self.state, self.phase, self.message = program, "running", "starting", ""
            self.runs, self.started, self.next_at = 0, time.monotonic(), 0.0
            self.cancelled = threading.Event()
            threading.Thread(target=self._run, args=(program, self.cancelled), daemon=True).start()

    def cancel(self) -> bool:
        """End the program. Once this returns it sends no more moves; the caller stops the motor."""
        with self.lock:
            if not self.running:
                return False
            self.cancelled.set()
            self._end("stopped", "Stopped by user")
            return True

    def _end(self, state: str, message: str = ""):
        self.ended = time.monotonic()
        self.state, self.phase, self.message = state, "", message

    def _check_limits(self, p: Program):
        s = self.settings
        if s["soft_limits"]:
            for pos in (p.start, p.stop):
                if not s["left_limit"] <= pos <= s["right_limit"]:
                    raise ProgramRejectedError(
                        f"Position {pos} is outside the software limits "
                        f"({s['left_limit']} to {s['right_limit']})")

    def _run(self, p: Program, cancelled: threading.Event):
        state, message, stop_motor = "finished", "", False
        try:
            while True:
                self._move(p, p.start, "going to start", cancelled)
                self._move(p, p.stop, "running", cancelled)
                self.runs += 1
                # A run that overran its slot is followed immediately by the next one
                self.next_at = max(self.next_at + p.interval_s, time.monotonic() - self.started)
                if self.next_at >= p.duration_s:
                    break
                self.phase = "waiting"
                while (left := self.started + self.next_at - time.monotonic()) > 0:
                    if cancelled.wait(min(left, 0.25)):
                        raise _Cancelled
                    self._poll(cancelled)
        except _Cancelled:
            return
        except _MotorFault as e:
            state, message = "error", str(e)
        except Exception as e:
            state, message, stop_motor = "error", str(e) or type(e).__name__, True
        with self.lock:
            if cancelled.is_set():  # the user's stop got there first
                return
            if stop_motor:
                try:
                    self.motor.send("X")
                except Exception as e:
                    message += f" (and the stop command failed: {e})"
            self._end(state, message)

    def _poll(self, cancelled: threading.Event) -> tuple[int, bool]:
        """Return (position, busy); raise if the motor has faulted."""
        for attempt in range(MAX_BAD_REPLIES):
            if cancelled.is_set():
                raise _Cancelled
            try:
                # Status first: if it says the move ended, the position is the final one
                flags = decode_status(self.motor.report_int("RW"))
                faults = [f for f in FAULTS if flags[f]]
                if faults:
                    raise _MotorFault("Motor fault: " + ", ".join(faults))
                return self.motor.report_int("RP"), flags["Busy Trajectory"]
            except BadReplyError:
                if attempt == MAX_BAD_REPLIES - 1:
                    raise
        raise AssertionError("unreachable")

    def _move(self, p: Program, target: int, phase: str, cancelled: threading.Event):
        if self.phase == "starting":  # like Go, the first move may power on a motor that is off
            pos = self.motor.report_int("RP")
        else:
            pos, _ = self._poll(cancelled)
        with self.lock:
            if cancelled.is_set():
                raise _Cancelled
            self._check_limits(p)
            self.phase = phase
            self.motor.send(f"MP {velocity_accel(p.velocity, p.accel)} P={target} G")
        deadline = time.monotonic() + 1.5 * move_seconds(target - pos, p.velocity, p.accel) + 10
        idle_since = None
        while True:
            if cancelled.wait(POLL_S):
                raise _Cancelled
            pos, busy = self._poll(cancelled)
            now = time.monotonic()
            if busy:
                idle_since = None
            elif abs(pos - target) <= TOLERANCE:
                return
            else:
                idle_since = idle_since or now
                if now - idle_since > SETTLE_S:
                    raise RuntimeError(f"Motor stopped at {pos}, short of {target}")
            if now > deadline:
                raise RuntimeError(f"Move to {target} took too long (now at {pos})")
