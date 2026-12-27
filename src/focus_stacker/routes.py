"""/api routes, plus the motors, settings and cameras they share.

Slider commands are at /api/..., rotator commands at /api/rotator/.... Stop, S and OFF go
to every connected motor.
"""
from fastapi import APIRouter

from . import config
from . import camera as cameras
from .axes import Axis
from .motor import Motor, NotConnectedError
from .protocol import COUNTS_PER_REV, MODEL, decode_status, velocity_accel
from .programs import ProgramStore
from .runner import ProgramRunner
from .schemas import (ContinuousShot, Jog, Move, Program, Raw, RotatorSettings, Settings, SmsShot,
                      Velocity)
from .shots import plan_continuous, plan_sms, start_continuous, start_sms
from .simulator import SIM_STOPS

router = APIRouter(prefix="/api")

motor = Motor(config.PORT, config.BAUD, config.ADDR, "Slider", sim_stops=SIM_STOPS)
settings = {"velocity": 5.0, "fast_velocity": 1000.0, "accel": 10.0,
            "left_limit": -100000, "right_limit": 100000, "soft_limits": True, "mm_per_rev": 0.0}
rotator_motor = Motor(config.ROTATOR_PORT, config.ROTATOR_BAUD, config.ROTATOR_ADDR, "Rotator")
rotator_settings = {"velocity": 5.0, "fast_velocity": 60.0, "accel": 10.0, "counts_per_rev": COUNTS_PER_REV}

slider = Axis("slider", motor, settings)
rotator = Axis("rotator", rotator_motor, rotator_settings)
AXES = (slider, rotator)

store = ProgramStore(config.PROGRAMS_FILE)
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


def axis_status(axis: Axis) -> dict:
    m = axis.motor
    out = {"connected": m.connected, "port": m.port, "address": m.addr, "settings": axis.settings}
    if m.connected:
        try:
            word = m.report_int("RW")
            out.update(position=m.report_int("RP"), status_word=word, flags=decode_status(word))
        except Exception as e:
            out["error"] = str(e)
    return out


def axis_routes(axis: Axis, settings_model) -> APIRouter:
    """Manual control of one motor."""
    r = APIRouter()
    m, s = axis.motor, axis.settings

    @r.post("/connect")
    def connect():
        m.connect()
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
            "camera": {"hardware": config.HARDWARE, "red_trigger": config.RED_TRIGGER,
                       "recording": red.recording, "photos": sony.photos}}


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
