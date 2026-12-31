"""Shot modes: shoot-move-shoot with the Sony, and continuous recording with the RED.

Both run one slider pass per rotator division, turning the subject between passes. With one
division the rotator is not used and need not be connected.
"""
import math
import threading
import time

from .camera import RedRecorder, SonyCamera
from .protocol import COUNTS_PER_REV
from .runner import ProgramRejectedError, ProgramRunner
from .schemas import ContinuousShot, RotatorPlan, SmsShot

RUNUP_MARGIN_S = 0.1  # extra time at full speed before recording may start


class PlanError(ValueError):
    """The shot cannot be done as set up."""


def move_s(counts: float, rpm: float, accel: float) -> float:
    """Time a trapezoidal move takes from rest to rest."""
    d, v, a = abs(counts), rpm / 60 * COUNTS_PER_REV, accel * COUNTS_PER_REV
    if d == 0:
        return 0.0
    if d >= v * v / a:  # reaches full speed
        return d / v + v / a
    return 2 * math.sqrt(d / a)


def runup_counts(rpm: float, accel: float) -> float:
    """Distance needed to reach rpm from rest."""
    v, a = rpm / 60 * COUNTS_PER_REV, accel * COUNTS_PER_REV
    return v * v / (2 * a)


def rotation_targets(base: int, counts_per_rev: int, r: RotatorPlan, reverse: bool = False) -> list[int]:
    """Rotator position for each pass, then where it ends. base is where it is now. Each is rounded
    from the first, so rounding errors don't add up. reverse: the rotator's Reverse direction."""
    flip = -1 if reverse else 1
    sign = flip * r.direction
    if r.mode == "full":
        first = base
        step = counts_per_rev / r.divisions
    else:
        # The start angle's position nearest to where the rotator is now, whichever turn that is on
        raw = flip * r.start_deg / 360 * counts_per_rev
        first = round(raw + counts_per_rev * round((base - raw) / counts_per_rev))
        step = r.span_deg / (r.divisions - 1) / 360 * counts_per_rev
    targets = [first + sign * round(k * step) for k in range(r.divisions)]
    if not r.finish_revolution or not r.uses_rotator:
        end = targets[-1]
    elif r.mode == "full":
        end = first + sign * counts_per_rev
    else:
        end = first
    return targets + [end]


def _check_limits(slider: dict, *positions: int):
    if slider["soft_limits"]:
        lo, hi = slider["left_limit"], slider["right_limit"]
        bad = [p for p in positions if not lo <= p <= hi]
        if bad:
            raise PlanError(f"Position {bad[0]} is outside the slider limits ({lo} to {hi})")


def _rotator_summary(r: RotatorPlan, rotator: dict) -> dict:
    step_deg = 360 / r.divisions if r.mode == "full" else r.span_deg / (r.divisions - 1)
    turn = rotator["counts_per_rev"] * step_deg / 360
    return {"passes": r.divisions, "degrees_per_pass": step_deg, "counts_per_turn": turn,
            "rotator_mode": r.mode, "span_deg": r.span_deg,
            "turn_s": move_s(turn, r.velocity, r.accel) + r.settle_s if r.uses_rotator else 0.0,
            "uses_rotator": r.uses_rotator}


def sms_positions(shot: SmsShot) -> list[int]:
    d = 1 if shot.stop > shot.start else -1
    span = abs(shot.stop - shot.start)
    if shot.photos is not None:
        if shot.photos - 1 > span:
            raise PlanError(f"{shot.photos} photos need at least {shot.photos - 1} counts between start "
                            f"and stop, not {span}")
        return [shot.start + d * round(i * span / (shot.photos - 1)) for i in range(shot.photos)]
    n = span // shot.step + 1
    if n > 100000:
        raise PlanError(f"{n} photos per pass is too many")
    out = [shot.start + d * i * shot.step for i in range(n)]
    if shot.include_stop and out[-1] != shot.stop:
        out.append(shot.stop)
    return out


def plan_sms(shot: SmsShot, slider: dict, rotator: dict) -> dict:
    positions = sms_positions(shot)
    if len(positions) < 2:
        raise PlanError("A pass needs at least 2 photos: make the step smaller")
    _check_limits(slider, *positions)
    rot = _rotator_summary(shot.rotator, rotator)
    per_photo = shot.settle_s + shot.focus_s + shot.press_s + shot.after_s
    pass_s = len(positions) * per_photo + sum(
        move_s(b - a, shot.velocity, shot.accel) for a, b in zip(positions, positions[1:]))
    back_s = 0.0 if shot.alternate else move_s(positions[-1] - positions[0], _return_rpm(shot), shot.accel)
    n = shot.rotator.divisions
    steps = sorted({abs(b - a) for a, b in zip(positions, positions[1:])})
    return {**rot, "positions": positions, "photos_per_pass": len(positions), "photos": len(positions) * n,
            "step_min": steps[0], "step_max": steps[-1],
            "estimate_s": n * pass_s + (n - 1) * (back_s + rot["turn_s"])}


def plan_continuous(shot: ContinuousShot, slider: dict, rotator: dict) -> dict:
    d = 1 if shot.stop > shot.start else -1
    v = shot.speed / 60 * COUNTS_PER_REV
    runup = runup_counts(shot.speed, shot.accel)
    before = math.ceil(round(runup + v * (shot.preroll_s + RUNUP_MARGIN_S), 6))
    after = math.ceil(round(runup + v * (shot.postroll_s + RUNUP_MARGIN_S), 6))
    run_from, run_to = shot.start - d * before, shot.stop + d * after
    record_from = shot.start - d * round(v * shot.preroll_s)
    record_to = shot.stop + d * round(v * shot.postroll_s)
    try:
        _check_limits(slider, run_from, run_to)
    except PlanError as e:
        raise PlanError(f"{e}. At {shot.speed:g} RPM the slider needs {before} counts before start and "
                        f"{after} after stop to reach full speed and stop again: move start and stop "
                        "inward, or lower the speed or raise the acceleration") from None
    rot = _rotator_summary(shot.rotator, rotator)
    n = shot.rotator.divisions
    run_s = move_s(run_to - run_from, shot.speed, shot.accel)
    back_s = 0.0 if shot.alternate else move_s(run_to - run_from, _return_rpm(shot), shot.accel)
    record_s = abs(record_to - record_from) / v
    return {**rot, "run_from": run_from, "run_to": run_to, "runup_counts": round(runup),
            "record_from": record_from, "record_to": record_to, "record_s": record_s,
            "estimate_s": n * (run_s + shot.pause_s) + (n - 1) * (back_s + rot["turn_s"])}


def _return_rpm(shot: SmsShot | ContinuousShot) -> float:
    """Speed for getting into place for a pass, which isn't filmed: the return speed if set."""
    return shot.return_velocity or (shot.velocity if isinstance(shot, SmsShot) else shot.speed)


def _axes_for(runner: ProgramRunner, r: RotatorPlan):
    return [runner.slider] + ([runner.rotator] if r.uses_rotator else [])


def start_sms(runner: ProgramRunner, shot: SmsShot, sony: SonyCamera):
    with runner.manual_control():
        plan = _plan(plan_sms, shot, runner)
        runner.launch("Shoot-move-shoot", lambda c: _run_sms(runner, shot, plan, sony, c),
                      _axes_for(runner, shot.rotator), total=plan["photos"], unit="photos",
                      estimate_s=plan["estimate_s"])


def start_continuous(runner: ProgramRunner, shot: ContinuousShot, red: RedRecorder):
    with runner.manual_control():
        if red.camera_recording:
            raise ProgramRejectedError("The RED is already recording. Stop it on the camera first.")
        plan = _plan(plan_continuous, shot, runner)
        runner.launch("Continuous", lambda c: _run_continuous(runner, shot, plan, red, c),
                      _axes_for(runner, shot.rotator), total=shot.rotator.divisions, unit="passes",
                      estimate_s=plan["estimate_s"])


def start_rotator_test(runner: ProgramRunner, r: RotatorPlan):
    """The rotator's part of a shot on its own: each turn, then the settle time, with no slider moves
    or photos. Checks the divisions and counts per turn."""
    if not r.uses_rotator:
        raise ProgramRejectedError("Test passes needs at least 2 passes")
    rot = _rotator_summary(r, runner.rotator.settings)
    with runner.manual_control():
        runner.launch("Rotator test", lambda c: _run_rotator_test(runner, r, c), [runner.rotator],
                      total=r.divisions, unit="passes", estimate_s=r.divisions * rot["turn_s"])


def _run_rotator_test(runner: ProgramRunner, r: RotatorPlan, cancelled: threading.Event) -> str:
    targets = _rotator_plan(runner, r)
    for k in range(r.divisions):
        if _turns_before(r, k):
            _turn(runner, r, targets[k], f"pass {k + 1}/{r.divisions}", cancelled, first=k == _first_turn(r))
        runner.done = k + 1
    if targets[-1] != targets[-2]:
        _turn(runner, r, targets[-1], _finish_label(r), cancelled)
    step = 360 / r.divisions if r.mode == "full" else r.span_deg / (r.divisions - 1)
    return f"Turned through {r.divisions} passes, {step:g}° apart"


def _plan(fn, shot, runner: ProgramRunner) -> dict:
    try:
        return fn(shot, runner.slider.settings, runner.rotator.settings)
    except PlanError as e:
        raise ProgramRejectedError(str(e)) from None


def _turn(runner: ProgramRunner, r: RotatorPlan, target: int, label: str, cancelled: threading.Event,
          first: bool = False):
    runner.move(runner.rotator.motor, target, r.velocity, r.accel, f"{label}: turning", cancelled,
                motor_may_be_off=first)
    runner.wait(r.settle_s, cancelled)


def _rotator_plan(runner: ProgramRunner, r: RotatorPlan) -> list[int] | None:
    if not r.uses_rotator:
        return None
    base = runner.rotator.motor.report_int("RP")
    s = runner.rotator.settings
    return rotation_targets(base, s["counts_per_rev"], r, s.get("reverse", False))


def _first_turn(r: RotatorPlan) -> int:
    """The pass that is turned to first: an angle range goes to its start angle before pass 1;
    a full turn starts where the rotator is."""
    return 0 if r.mode == "range" else 1


def _turns_before(r: RotatorPlan, k: int) -> bool:
    return r.uses_rotator and k >= _first_turn(r)


def _finish_label(r: RotatorPlan) -> str:
    return "finishing the revolution" if r.mode == "full" else "turning back to the start angle"


def _run_sms(runner: ProgramRunner, shot: SmsShot, plan: dict, sony: SonyCamera,
             cancelled: threading.Event) -> str:
    slider = runner.slider.motor
    targets = _rotator_plan(runner, shot.rotator)
    n, first_move = shot.rotator.divisions, True

    def check():
        runner.check_slider_limits(*plan["positions"])

    for k in range(n):
        label = f"pass {k + 1}/{n}"
        if targets and _turns_before(shot.rotator, k):
            _turn(runner, shot.rotator, targets[k], label, cancelled, first=k == _first_turn(shot.rotator))
        positions = plan["positions"][::-1] if shot.alternate and k % 2 else plan["positions"]
        for i, pos in enumerate(positions):
            where = f"{label}, photo {i + 1}/{len(positions)}"
            rpm = _return_rpm(shot) if i == 0 else shot.velocity  # to the pass's first photo: returning
            runner.move(slider, pos, rpm, shot.accel, f"{where}: {'returning' if i == 0 else 'moving'}",
                        cancelled, check, motor_may_be_off=first_move)
            first_move = False
            runner.wait(shot.settle_s, cancelled)
            runner.phase = f"{where}: shooting"
            sony.capture(shot.focus_s, shot.press_s)
            runner.done += 1
            runner.wait(shot.after_s, cancelled)
        runner.runs = k + 1
    if targets and targets[-1] != targets[n - 1]:
        _turn(runner, shot.rotator, targets[-1], _finish_label(shot.rotator), cancelled)
    return f"{runner.done} photos in {n} pass(es)"


def _run_continuous(runner: ProgramRunner, shot: ContinuousShot, plan: dict, red: RedRecorder,
                    cancelled: threading.Event) -> str:
    slider = runner.slider.motor
    targets = _rotator_plan(runner, shot.rotator)
    n = shot.rotator.divisions

    def check():
        runner.check_slider_limits(plan["run_from"], plan["run_to"])

    ends = (plan["run_from"], plan["run_to"])
    marks = (plan["record_from"], plan["record_to"])
    took = []
    try:
        for k in range(n):
            label = f"pass {k + 1}/{n}"
            reverse = shot.alternate and k % 2
            run_from, run_to = ends[::-1] if reverse else ends
            rec_on, rec_off = marks[::-1] if reverse else marks
            if targets and _turns_before(shot.rotator, k):
                _turn(runner, shot.rotator, targets[k], label, cancelled, first=k == _first_turn(shot.rotator))
            runner.move(slider, run_from, _return_rpm(shot), shot.accel, f"{label}: going to the run-up",
                        cancelled, check, motor_may_be_off=k == 0)
            d = 1 if run_to > run_from else -1
            times = {}

            def on_sample(pos):
                # Recording starts and ends only between the run-up and the slow-down, at full speed
                if not red.recording and "on" not in times and (pos - rec_on) * d >= 0:
                    red.start()
                    times["on"] = time.monotonic()
                    runner.phase = f"{label}: recording"
                elif red.recording and (pos - rec_off) * d >= 0:
                    red.stop()
                    times["off"] = time.monotonic()
                    runner.phase = f"{label}: slowing down"

            runner.move(slider, run_to, shot.speed, shot.accel, f"{label}: speeding up", cancelled,
                        check, poll_s=0.005, on_sample=on_sample)
            if red.recording:  # the move ended before passing the mark; shouldn't happen
                red.stop()
                times["off"] = time.monotonic()
            if "on" not in times:
                raise RuntimeError(f"{label}: the slider never reached the recording start")
            took.append(times["off"] - times["on"])
            runner.done = runner.runs = k + 1
            runner.phase = f"{label}: pause"
            runner.wait(shot.pause_s, cancelled)
        if targets and targets[-1] != targets[n - 1]:
            _turn(runner, shot.rotator, targets[-1], _finish_label(shot.rotator), cancelled)
    finally:
        red.stop()  # never leave the camera recording, whatever ended the job
    return (f"{n} pass(es) recorded, {min(took):.1f}–{max(took):.1f} s each "
            f"(planned {plan['record_s']:.1f} s)")
