"""Runs one background job at a time: a saved program, finding the limits, or a shot.

A program goes to the start position, then to the stop position, on a schedule. Finding the
limits drives to each hard stop in turn. Shots are in shots.py and use move() and poll() here.
A job ends itself on any motor fault and never sends another move afterwards: on this firmware
a G clears a position-error fault and powers the motor again, so a retry would push on an
obstruction. While a job runs, manual commands to every motor are refused.
"""
import threading
import time
from collections import deque
from contextlib import contextmanager

from .axes import Axis
from .motor import BadReplyError, Motor, NotConnectedError
from .protocol import COUNTS_PER_REV, decode_status, velocity_accel
from .schemas import Program

FAULTS = ("Excessive Position Error", "Excessive Temperature", "Motor (Drive) Off")
POLL_S = 0.1
TOLERANCE = 50        # counts from the target that still count as arrived
SETTLE_S = 2.0        # time allowed to close in on the target once the move has ended
MAX_BAD_REPLIES = 3   # consecutive garbled replies before giving up

# Finding the limits
# A hard stop is found by any of three checks. The encoder is on the motor shaft, so if anything
# between it and the carriage gives (coupling, belt, screw, bumper), the shaft keeps turning a
# little after the carriage stops, and only the second and third checks see it.
STALL_WINDOW_S = 0.1      # stopped: over this long,
STALL_FRACTION = 0.25     #   it covered under this share of the planned distance
SLOW_WINDOW_S = 0.3       # slowed down: over this long,
SLOW_FRACTION = 0.8       #   it covered under this share of the planned distance
LAG_COUNTS = 200          # fell behind: since starting, it is this many counts behind plan,
LAG_SPEED_S = 0.1         #   plus this many seconds of travel at full speed,
LAG_TRAVEL = 0.01         #   plus this share of the planned travel
MIN_WINDOW_COUNTS = 10    # the planned distance in the first window must be at least this
MAX_FIND_RPM = 60
SAMPLE_S = 0.01           # pause between position reads, so status requests can get in
MAX_SAMPLE_GAP_S = 0.25   # reads slower than this could not see a stall in time
LIMIT_MARGIN = 200        # counts between each hard stop and its software limit


class ProgramRunningError(Exception):
    """The request conflicts with the running job."""


class ProgramRejectedError(Exception):
    """The job cannot run with the current settings."""


class Cancelled(Exception):
    """The user stopped the job."""


class _MotorFault(Exception):
    pass


def move_seconds(counts: int, rpm: float, accel: float) -> float:
    """Upper estimate of the time a move takes."""
    rev_per_s = rpm / 60
    return abs(counts) / COUNTS_PER_REV / rev_per_s + rev_per_s / accel


def planned_counts(t: float, rpm: float, accel: float) -> float:
    """Distance the trajectory covers in its first t seconds, starting from rest."""
    v = rpm / 60 * COUNTS_PER_REV
    a = accel * COUNTS_PER_REV
    t_acc = v / a
    return a * t * t / 2 if t < t_acc else v * (t - t_acc / 2)


class ProgramRunner:
    def __init__(self, slider: Axis, rotator: Axis):
        self.slider, self.rotator = slider, rotator
        self.lock = threading.Lock()  # held while sending a move, so a stop can't be overtaken
        self.cancelled = threading.Event()
        self.name: str | None = None
        self.state = "idle"  # idle, running, finished, stopped, error
        self.phase = ""
        self.message = ""
        self.runs = 0
        self.done = self.total = 0   # progress of a shot, in photos or passes
        self.unit = ""
        self.estimate_s: float | None = None
        self.started = self.ended = self.next_at = 0.0

    @property
    def running(self) -> bool:
        return self.state == "running"

    def status(self) -> dict:
        now = time.monotonic() if self.running else self.ended
        return {"name": self.name, "state": self.state,
                "phase": self.phase, "message": self.message, "runs": self.runs,
                "elapsed_s": round(now - self.started, 1),
                "done": self.done, "total": self.total, "unit": self.unit, "estimate_s": self.estimate_s,
                "next_run_in_s": round(max(0.0, self.next_at - (now - self.started)), 1)
                if self.phase == "waiting" else None}

    @contextmanager
    def manual_control(self):
        """Hold off job starts while a manual command is sent; refuse if a job is running."""
        with self.lock:
            if self.running:
                raise ProgramRunningError(f"{self.name!r} is running. Stop it first.")
            yield

    def start(self, program: Program):
        with self.manual_control():
            self._check_limits(program)
            self.launch(program.name, lambda cancelled: self._run_program(program, cancelled), [self.slider])

    def find_limits(self):
        """Drive to the motor end, then the far end, and set the software limits just inside."""
        rpm, accel = self.slider.settings["velocity"], self.slider.settings["accel"]
        with self.manual_control():
            if not 0 < rpm <= MAX_FIND_RPM:
                raise ProgramRejectedError(f"Velocity must be above 0 and at most {MAX_FIND_RPM} RPM "
                                           "to find the limits")
            if accel <= 0 or planned_counts(STALL_WINDOW_S, rpm, accel) < MIN_WINDOW_COUNTS:
                raise ProgramRejectedError(
                    "Velocity or acceleration too low to tell a hard stop from slow motion: the motor "
                    f"must cover {MIN_WINDOW_COUNTS} counts in its first {STALL_WINDOW_S} s "
                    "(at least 3 RPM and 1 rev/s²)")
            self.launch("Find limits", lambda cancelled: self._find_limits(rpm, accel, cancelled), [self.slider])

    def cancel(self) -> bool:
        """End the job. Once this returns it sends no more moves; the caller stops the motor."""
        with self.lock:
            if not self.running:
                return False
            self.cancelled.set()
            self._end("stopped", "Stopped by user")
            return True

    def launch(self, name: str, body, axes: list[Axis], total: int = 0, unit: str = "",
               estimate_s: float | None = None):
        """Start body(cancelled) in the background; it returns the final message. Hold self.lock."""
        for axis in axes:  # fail here, not in the background, if a motor is not answering
            if not axis.motor.connected:
                raise NotConnectedError(f"{axis.label} is not connected")
            axis.motor.report_int("RP")
        self.name, self.state, self.phase, self.message = name, "running", "starting", ""
        self.runs, self.started, self.next_at = 0, time.monotonic(), 0.0
        self.done, self.total, self.unit, self.estimate_s = 0, total, unit, estimate_s
        self.cancelled = threading.Event()
        threading.Thread(target=self._run, args=(body, self.cancelled), daemon=True).start()

    def _end(self, state: str, message: str = ""):
        self.ended = time.monotonic()
        self.state, self.phase, self.message = state, "", message

    def _check_limits(self, p: Program):
        self.check_slider_limits(p.start, p.stop)

    def check_slider_limits(self, *positions: int):
        s = self.slider.settings
        if s["soft_limits"]:
            for pos in positions:
                if not s["left_limit"] <= pos <= s["right_limit"]:
                    raise ProgramRejectedError(
                        f"Position {pos} is outside the software limits "
                        f"({s['left_limit']} to {s['right_limit']})")

    def _run(self, body, cancelled: threading.Event):
        state, stop_motor = "finished", False
        try:
            message = body(cancelled) or ""
        except Cancelled:
            return
        except _MotorFault as e:
            state, message = "error", str(e)
        except Exception as e:
            state, message, stop_motor = "error", str(e) or type(e).__name__, True
        with self.lock:
            if cancelled.is_set():  # the user's stop got there first
                return
            if stop_motor:
                for axis in (self.slider, self.rotator):
                    if axis.motor.connected:
                        try:
                            axis.motor.send("X")
                        except Exception as e:
                            message += f" (and stopping the {axis.label.lower()} failed: {e})"
            self._end(state, message)

    def _run_program(self, p: Program, cancelled: threading.Event):
        def check():
            self._check_limits(p)

        m = self.slider.motor
        while True:
            self.move(m, p.start, p.velocity, p.accel, "going to start", cancelled, check,
                      motor_may_be_off=self.phase == "starting")  # like Go, it may power on a motor that is off
            self.move(m, p.stop, p.velocity, p.accel, "running", cancelled, check)
            self.runs += 1
            # A run that overran its slot is followed immediately by the next one
            self.next_at = max(self.next_at + p.interval_s, time.monotonic() - self.started)
            if self.next_at >= p.duration_s:
                return
            self.phase = "waiting"
            while (left := self.started + self.next_at - time.monotonic()) > 0:
                if cancelled.wait(min(left, 0.25)):
                    raise Cancelled
                self.poll(m, cancelled)

    def _find_limits(self, rpm: float, accel: float, cancelled: threading.Event) -> str:
        """The motor end limit becomes 0 and the far end limit a positive count."""
        _, near = self._drive_to_stop(-1, rpm, accel, "seeking motor end", cancelled)
        low = -LIMIT_MARGIN
        with self.lock:
            if cancelled.is_set():
                raise Cancelled
            # Resting on the motor-end stop: number from here, so the limit just inside it is 0
            self.slider.motor.send(f"O={low}")
            self.slider.settings["left_limit"] = 0
        high, far = self._drive_to_stop(1, rpm, accel, "seeking far end", cancelled)
        if high - low <= 2 * LIMIT_MARGIN:
            raise RuntimeError(f"Hard stops found only {high - low} counts apart. The motor end limit is "
                               "now 0; the far end limit was not changed.")
        right = high - LIMIT_MARGIN
        self.slider.settings.update(left_limit=0, right_limit=right)
        self.move(self.slider.motor, right, rpm, accel, "backing off", cancelled, motor_may_be_off=True)
        return (f"Limits set to 0 and {right}. The hard stops are at {low} and {high}, "
                f"{high - low} counts apart (motor end: {near}; far end: {far}).")

    def _drive_to_stop(self, direction: int, rpm: float, accel: float, phase: str,
                       cancelled: threading.Event) -> tuple[int, str]:
        """Drive at rpm until held back, turn the motor off; return the position and which check fired."""
        m = self.slider.motor
        pos0 = m.report_int("RP")
        speed = rpm / 60 * COUNTS_PER_REV
        with self.lock:
            if cancelled.is_set():
                raise Cancelled
            self.phase = phase
            m.send(f"MV {velocity_accel(direction * rpm, accel)} G")
            sent = last = time.monotonic()
        samples = deque()  # (time, position) over the last SLOW_WINDOW_S and a bit
        pos, lag = pos0, 0.0

        def covered(age: float, now: float) -> tuple[float, float] | None:
            """(distance moved, distance planned) since the newest read at least age old."""
            for then, old in reversed(samples):
                if then <= now - age:
                    return ((pos - old) * direction,
                            planned_counts(now - sent, rpm, accel) - planned_counts(then - sent, rpm, accel))
            return None

        def note(now: float) -> str:
            c = covered(SLOW_WINDOW_S, now) or covered(STALL_WINDOW_S, now)
            share = f", covering {c[0] / c[1]:.0%} of the planned distance just before" if c and c[1] else ""
            return f" while {phase}, near {pos}, {lag:.0f} counts behind plan{share}"

        reason = None
        while not reason:
            # The first read waits a little longer, so the G has turned the motor on
            if cancelled.wait(SAMPLE_S if samples else POLL_S):
                raise Cancelled
            try:
                pos, _ = self.poll(m, cancelled)
            except _MotorFault as e:
                raise _MotorFault(f"{e}{note(time.monotonic())}") from None
            now = time.monotonic()
            if now - last > MAX_SAMPLE_GAP_S:
                raise RuntimeError(f"Position reads took {now - last:.2f} s, too slow to detect "
                                   "a hard stop. Stopped.")
            last = now
            samples.append((now, pos))
            while len(samples) > 2 and samples[1][0] <= now - SLOW_WINDOW_S:
                samples.popleft()
            planned_total = planned_counts(now - sent, rpm, accel)
            lag = planned_total - (pos - pos0) * direction
            stopped, slowed = covered(STALL_WINDOW_S, now), covered(SLOW_WINDOW_S, now)
            if stopped and stopped[0] < STALL_FRACTION * stopped[1]:
                reason = "stopped moving"
            elif slowed and slowed[0] < SLOW_FRACTION * slowed[1]:
                reason = "slowed down"
            elif lag > LAG_COUNTS + speed * LAG_SPEED_S + LAG_TRAVEL * planned_total:
                reason = "fell behind"
        with self.lock:
            if cancelled.is_set():
                raise Cancelled
            m.send("OFF")  # stop pushing on the hard stop at once
        if cancelled.wait(POLL_S):
            raise Cancelled
        return m.report_int("RP"), reason

    def wait(self, seconds: float, cancelled: threading.Event):
        if seconds > 0 and cancelled.wait(seconds):
            raise Cancelled
        if cancelled.is_set():
            raise Cancelled

    def poll(self, motor: Motor, cancelled: threading.Event) -> tuple[int, bool]:
        """Return (position, busy); raise if the motor has faulted."""
        for attempt in range(MAX_BAD_REPLIES):
            if cancelled.is_set():
                raise Cancelled
            try:
                # Status first: if it says the move ended, the position is the final one
                flags = decode_status(motor.report_int("RW"))
                faults = [f for f in FAULTS if flags[f]]
                if faults:
                    raise _MotorFault(f"{motor.name} fault: " + ", ".join(faults))
                return motor.report_int("RP"), flags["Busy Trajectory"]
            except BadReplyError:
                if attempt == MAX_BAD_REPLIES - 1:
                    raise
        raise AssertionError("unreachable")

    def move(self, motor: Motor, target: int, rpm: float, accel: float, phase: str,
             cancelled: threading.Event, check=None, motor_may_be_off: bool = False,
             poll_s: float = POLL_S, on_sample=None) -> int:
        """Position move; return once it has arrived. on_sample(pos) is called after every read."""
        if motor_may_be_off:  # the G powers it on, so "Motor Off" is not a fault yet
            pos = motor.report_int("RP")
        else:
            pos, _ = self.poll(motor, cancelled)
        with self.lock:
            if cancelled.is_set():
                raise Cancelled
            if check:
                check()
            self.phase = phase
            motor.send(f"MP {velocity_accel(rpm, accel)} P={target} G")
        deadline = time.monotonic() + 1.5 * move_seconds(target - pos, rpm, accel) + 10
        idle_since, first = None, True
        while True:
            # The first read waits a little longer, so the G has turned the motor on
            if cancelled.wait(POLL_S if first else poll_s):
                raise Cancelled
            first = False
            pos, busy = self.poll(motor, cancelled)
            if on_sample:
                on_sample(pos)
            now = time.monotonic()
            if busy:
                idle_since = None
            elif abs(pos - target) <= TOLERANCE:
                return pos
            else:
                idle_since = idle_since or now
                if now - idle_since > SETTLE_S:
                    raise RuntimeError(f"{motor.name} stopped at {pos}, short of {target}")
            if now > deadline:
                raise RuntimeError(f"Move to {target} took too long (now at {pos})")
