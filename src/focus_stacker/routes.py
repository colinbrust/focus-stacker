"""/api routes, plus the motors, settings and cameras they share.

Slider commands are at /api/..., rotator commands at /api/rotator/.... Stop, S and OFF go
to every connected motor.
"""
import logging
import time

from fastapi import APIRouter, HTTPException

from . import config
from . import camera as cameras
from .axes import Axis
from .devices import DeviceStore, adapter, find_adapter, probe, usb_ports
from . import motor as motor_module
from .motor import BadReplyError, Motor, NotConnectedError
from .protocol import COUNTS_PER_REV, MODEL, decode_status, velocity_accel
from .programs import ProgramStore
from .runner import ProgramRunner
from .schemas import (Assign, ContinuousShot, Hold, Jog, Move, Nudge, Program, Raw, RotatorPlan, RotatorSettings,
                      Settings, SmsShot, Velocity)
from .shots import plan_continuous, plan_sms, start_continuous, start_rotator_test, start_sms
from .simulator import SIM_STOPS

router = APIRouter(prefix="/api")
log = logging.getLogger("focus_stacker.routes")

motor = Motor(config.PORT, config.BAUD, config.ADDR, "Slider", sim_stops=SIM_STOPS)
settings = {"velocity": 5.0, "fast_velocity": 1000.0, "accel": 10.0,
            "left_limit": -100000, "right_limit": 100000, "soft_limits": True, "mm_per_rev": 0.0}
rotator_motor = Motor(config.ROTATOR_PORT, config.ROTATOR_BAUD, config.ROTATOR_ADDR, "Rotator")
rotator_settings = {"velocity": 5.0, "fast_velocity": 60.0, "accel": 10.0, "counts_per_rev": COUNTS_PER_REV,
                    "reverse": False}

slider = Axis("slider", motor, settings)
rotator = Axis("rotator", rotator_motor, rotator_settings)
AXES = (slider, rotator)
store = ProgramStore(config.PROGRAMS_FILE)
devices = DeviceStore(config.DEVICES_FILE)
RESET_WAIT_S = 5.0   # how long a reset motor gets to answer again


def use_saved_adapter(axis: Axis, ports=None) -> dict | None:
    """Point the motor at the adapter Detect assigned to it, wherever it is plugged in now."""
    saved = devices.load().get(axis.key)
    if config.SIMULATED or not saved:
        return None
    device = find_adapter(saved, usb_ports() if ports is None else ports)
    if device is None:
        raise NotConnectedError(f"The {axis.key}'s adapter ({saved.get('description') or saved.get('device')}) "
                                "isn't plugged in. Plug it in, or run Detect.")
    axis.motor.port, axis.motor.addr = device, saved["address"]
    return saved

def shares_port(axis: Axis) -> bool:
    """Another motor is set to the same port: a daisy chain, where a command to every motor
    (used to give a reset motor its address back) would rename all of them."""
    return any(a is not axis and a.motor.port == axis.motor.port for a in AXES)


def connect_axis(axis: Axis):
    if axis.motor.connected:
        return
    use_saved_adapter(axis)
    if not axis.motor.port:
        raise NotConnectedError(f"The {axis.key} isn't assigned to a motor yet. Click Detect and choose "
                                f"which motor is the {axis.key}.")
    axis.motor.connect(chain=shares_port(axis))


for _axis in AXES:
    try:
        use_saved_adapter(_axis)
    except Exception:
        pass  # reported when connecting

runner = ProgramRunner(slider, rotator)
sony, red = cameras.build()


def stop_all(cmd: str):
    """Send cmd to every connected motor, even if one of them fails."""
    connected = [a.motor for a in AXES if a.motor.connected]
    if not connected:
        raise NotConnectedError("No motor is connected")
    errors = []
    for m in connected:
        try:
            m.send(cmd)
        except Exception as e:
            errors.append(e)
    if errors:
        raise errors[0]


FAULT_FLAGS = ("Excessive Position Error", "Excessive Temperature", "Peak Over Current")
_last_faults: dict[str, tuple] = {}


def axis_status(axis: Axis) -> dict:
    m = axis.motor
    out = {"connected": m.connected, "port": m.port, "address": m.addr, "settings": axis.settings}
    if m.connected:
        try:
            word = m.report_int("RW")
            out.update(position=m.report_int("RP"), status_word=word, flags=decode_status(word))
            faults = tuple(f for f in FAULT_FLAGS if out["flags"][f])
            if faults and faults != _last_faults.get(axis.key):  # in the service log, for finding out why later
                log.warning("%s fault at position %s: %s (status word %s)", axis.label, out["position"],
                            ", ".join(faults), word)
            _last_faults[axis.key] = faults
        except Exception as e:
            out["error"] = str(e)
    return out


def axis_routes(axis: Axis, settings_model) -> APIRouter:
    """Manual control of one motor."""
    r = APIRouter()
    m, s = axis.motor, axis.settings

    @r.post("/connect")
    def connect():
        connect_axis(axis)
        return {"connected": True, "port": m.port}

    @r.post("/disconnect")
    def disconnect():
        if runner.cancel():
            stop_all("X")
        m.disconnect()
        return {"connected": False}

    @r.get("/settings")
    def get_settings():
        return s

    @r.post("/settings")
    def set_settings(new: settings_model):
        s.update(new.model_dump())
        return s

    @r.post("/move")
    def move(mv: Move):
        p = mv.position
        if s.get("soft_limits"):
            p = max(s["left_limit"], min(s["right_limit"], p))
        with runner.manual_control():
            m.send(f"MP {velocity_accel(s['velocity'], s['accel'])} P={p} G")
        return {"target": p}

    @r.post("/jog")
    def jog(j: Jog):
        rpm = s["fast_velocity"] if j.fast else s["velocity"]
        with runner.manual_control():
            if s.get("soft_limits"):  # jog toward the limit as a position move
                target = s["right_limit"] if j.direction > 0 else s["left_limit"]
                m.send(f"MP {velocity_accel(rpm, s['accel'])} P={target} G")
            else:
                m.send(f"MV {velocity_accel(rpm * (1 if j.direction > 0 else -1), s['accel'])} G")
        return {"ok": True}

    @r.post("/velocity")
    def velocity(v: Velocity):
        with runner.manual_control():
            m.send(f"MV {velocity_accel(v.rpm, v.accel)} G")
        return {"ok": True}

    @r.post("/hold")
    def hold(h: Hold):
        """Drive on, holding where it is now (a plain G would head back to the old target), or off."""
        with runner.manual_control():
            if h.on:
                m.send(f"MP {velocity_accel(s['velocity'], s['accel'])} P={m.report_int('RP')} G")
            else:
                m.send("OFF")
        return {"on": h.on}

    @r.post("/zero")
    def zero():
        with runner.manual_control():
            m.send("O=0")
        return {"ok": True}

    @r.post("/clear")
    def clear():
        with runner.manual_control():
            m.send("ZS")
        return {"ok": True}

    @r.get("/info")
    def info():
        return {"motor": axis.label, "model": MODEL, "address": m.addr, "port": m.port, "baud": m.baud,
                "encoder_counts_per_rev": COUNTS_PER_REV,
                "firmware_reply": m.send("RSP", reply=True)}

    @r.post("/reset")
    def reset():
        """Like a power cycle (Z): clears a fault the motor won't otherwise let go of. Keeps the numbering."""
        with runner.manual_control():
            try:
                before = m.report_int("RP")
            except BadReplyError:
                before = None
            if shares_port(axis):
                _reset_in_chain(axis)
            else:
                _reset_alone(axis)
            if before is not None:
                m.send(f"O={before}")  # the reset starts counting from 0; keep the old numbering
            return {"position": m.report_int("RP"), "status_word": m.report_int("RW"),
                    "kept_position": before is not None}

    def _reset_alone(axis):
        m.send("Z")
        time.sleep(0.5)
        deadline = time.monotonic() + RESET_WAIT_S
        while True:
            try:
                m.report_int("RP")
                return
            except BadReplyError:
                # The reset clears the motor's address; give it back once it is up again
                if m.recover_address(setup_chain=False):
                    return
                if time.monotonic() > deadline:
                    raise BadReplyError(f"{axis.label} did not answer after the reset. Power-cycle it, "
                                        "then Connect.")
                time.sleep(0.2)

    def _reset_in_chain(axis):
        # The reset clears this motor's address and ECHO, which cuts the Pi off from the whole
        # chain. The other motors keep theirs, so only this one is given its address again.
        m.send("Z")
        time.sleep(motor_module.BOOT_S)
        deadline = time.monotonic() + RESET_WAIT_S
        while True:
            m.claim_address(m.addr)
            try:
                m.report_int("RP")
                return
            except BadReplyError:
                if time.monotonic() > deadline:
                    raise BadReplyError(f"{axis.label} did not answer after the reset. Switch both motors "
                                        "off and on together, then Connect.")
                time.sleep(0.3)

    @r.post("/raw")
    def raw(cmd: Raw):
        with runner.manual_control():
            return {"reply": m.send(cmd.command, reply=True)}

    return r


router.include_router(axis_routes(slider, Settings))
router.include_router(axis_routes(rotator, RotatorSettings), prefix="/rotator")


@router.get("/status")
def status():
    return {"slider": axis_status(slider), "rotator": axis_status(rotator), "job": runner.status(),
            "simulated": config.SIMULATED, "assignments": _assignments(),
            "camera": {"hardware": config.HARDWARE, "red_trigger": config.RED_TRIGGER,
                       "recording": red.recording, "camera_recording": red.camera_recording,
                       "photos": sony.photos}}


@router.post("/stop")
def stop():          # decelerate to stop
    runner.cancel()
    stop_all("X")
    return {"ok": True}


@router.post("/estop")
def estop():         # abrupt stop
    runner.cancel()
    stop_all("S")
    return {"ok": True}


@router.post("/off")
def off():
    runner.cancel()
    stop_all("OFF")
    return {"ok": True}


@router.post("/find-limits")
def find_limits():
    runner.find_limits()
    return runner.status()


@router.get("/programs")
def list_programs() -> list[Program]:
    return store.list()


@router.post("/programs")
def save_program(p: Program) -> Program:
    store.save(p)
    return p


@router.delete("/programs/{name}")
def delete_program(name: str):
    store.delete(name)
    return {"ok": True}


@router.post("/programs/{name}/start")
def start_program(name: str):
    runner.start(store.get(name))
    return runner.status()


# Finding motors

def _assignments() -> dict:
    return {k: v for k, v in devices.load().items() if k in ("slider", "rotator")}


@router.post("/detect")
def detect():
    """Probe every USB serial adapter for motors. Remembers nothing until a motor is assigned."""
    if config.SIMULATED:
        raise HTTPException(409, "Detect finds real motors; this server is simulating them (SM_PORT=sim)")
    with runner.manual_control():
        ports = usb_ports()
        saved = _assignments()
        found = []
        for p in ports:
            info = adapter(p)
            chain = sum(find_adapter(v, [p]) == p.device for v in saved.values()) > 1
            for mot in probe(p.device, config.BAUD, chain):
                used = [k for k, v in saved.items()
                        if find_adapter(v, [p]) == p.device and v["address"] == mot["address"]]
                found.append(info | mot | {"assigned": used[0] if used else None})
        message = ""
        if not saved and len(found) == 1:  # only one motor: it must be the slider
            _assign(Assign(axis="slider", device=found[0]["device"], address=found[0]["address"]), ports)
            found[0]["assigned"] = "slider"
            message = "One motor found; it is now the slider."
        elif not saved and len(found) == 2:  # two motors: guess, and say how to check
            for axis_key, mot in zip(("slider", "rotator"), found):
                _assign(Assign(axis=axis_key, device=mot["device"], address=mot["address"]), ports)
                mot["assigned"] = axis_key
            message = ("Two motors found. Guessed which is which: use Nudge to check, and swap them "
                       "here if it's wrong.")
        elif set(saved) == {"slider"} and len(found) == 2 and [m["assigned"] for m in found].count("slider") == 1:
            new = next(m for m in found if not m["assigned"])  # the slider is known: the other is the rotator
            if not rotator.motor.connected:
                _assign(Assign(axis="rotator", device=new["device"], address=new["address"]), ports)
                new["assigned"] = "rotator"
                message = "The new motor is now the rotator. Use Nudge to check."
        for axis in AXES:  # re-point assigned motors at wherever their adapters are now
            if not axis.motor.connected:
                try:
                    use_saved_adapter(axis, ports)
                except NotConnectedError:
                    pass
        silent = [adapter(p) for p in ports if not any(m["device"] == p.device for m in found)]
        return {"ports": [adapter(p) for p in ports], "motors": found, "silent": silent, "message": message}


def _assign(a: Assign, ports=None):
    axis = slider if a.axis == "slider" else rotator
    if axis.motor.connected:
        raise HTTPException(409, f"Disconnect the {a.axis} first")
    data = devices.load()
    if a.device is None:
        data.pop(a.axis, None)
    else:
        ports = usb_ports() if ports is None else ports
        match = [p for p in ports if p.device == a.device]
        if not match:
            raise HTTPException(404, f"No USB serial adapter at {a.device}")
        other = "rotator" if a.axis == "slider" else "slider"
        mine = adapter(match[0]) | {"address": a.address}
        if other in data and find_adapter(data[other], match) == a.device and data[other]["address"] == a.address:
            if (slider if other == "slider" else rotator).motor.connected:
                raise HTTPException(409, f"That motor is the connected {other}")
            data.pop(other)  # a motor is one or the other
        data[a.axis] = mine
        axis.motor.port, axis.motor.addr = a.device, a.address
    devices.save(data)
    return _assignments()


@router.post("/assign")
def assign(a: Assign):
    with runner.manual_control():
        return _assign(a)


@router.post("/nudge")
def nudge(n: Nudge):
    """Move a motor a little and back, to see which one it is."""
    with runner.manual_control():
        m = Motor(n.device, config.BAUD, n.address, f"{n.device} address {n.address}")
        m.connect(recover=False)  # Detect has given it its address
        try:
            if decode_status(m.report_int("RW"))["Excessive Position Error"]:
                raise HTTPException(409, "That motor has a position-error fault. Reset it first.")
            pos = m.report_int("RP")
            for target in (pos + 60, pos):
                m.send(f"MP {velocity_accel(5, 10)} P={target} G")
                time.sleep(0.8)
        finally:
            m.disconnect()
    return {"ok": True}


# Shots

@router.post("/shots/sms/plan")
def sms_plan(shot: SmsShot):
    return plan_sms(shot, settings, rotator_settings)


@router.post("/shots/sms/start")
def sms_start(shot: SmsShot):
    start_sms(runner, shot, sony)
    return runner.status()


@router.post("/shots/continuous/plan")
def continuous_plan(shot: ContinuousShot):
    return plan_continuous(shot, settings, rotator_settings)


@router.post("/shots/continuous/start")
def continuous_start(shot: ContinuousShot):
    start_continuous(runner, shot, red)
    return runner.status()


@router.post("/rotator/test")
def rotator_test(plan: RotatorPlan):
    """Turn through the passes as a shot would, without the slider or a camera."""
    start_rotator_test(runner, plan)
    return runner.status()


# Camera tests (refused while a job runs)

@router.post("/camera/sony/test")
def sony_test(focus_s: float = 0.5, press_s: float = 0.5):
    with runner.manual_control():
        sony.capture(min(max(focus_s, 0), 10), min(max(press_s, 0.05), 10))
    return {"photos": sony.photos}


@router.post("/camera/red/start")
def red_start():
    with runner.manual_control():
        red.start()
    return {"recording": red.recording}


@router.post("/camera/red/stop")
def red_stop():
    red.stop()  # always allowed
    return {"recording": red.recording}
