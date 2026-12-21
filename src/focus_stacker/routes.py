"""/api routes, plus the motor and settings they share."""
from fastapi import APIRouter

from . import config
from .motor import Motor
from .protocol import COUNTS_PER_REV, MODEL, decode_status, velocity_accel
from .schemas import Jog, Move, Raw, Settings, Velocity

router = APIRouter(prefix="/api")

motor = Motor(config.PORT, config.BAUD, config.ADDR)
settings = {"velocity": 5.0, "fast_velocity": 1000.0, "accel": 10.0,
            "left_limit": -100000, "right_limit": 100000, "soft_limits": True}


@router.post("/connect")
def connect():
    motor.connect()
    return {"connected": True, "port": motor.port}


@router.post("/disconnect")
def disconnect():
    motor.disconnect()
    return {"connected": False}


@router.get("/status")
def status():
    if not motor.connected:
        return {"connected": False, "port": motor.port}
    pos = motor.report_int("RP")
    word = motor.report_int("RW")
    return {"connected": True, "port": motor.port, "position": pos, "status_word": word,
            "flags": decode_status(word),
            "settings": settings}


@router.get("/settings")
def get_settings():
    return settings


@router.post("/settings")
def set_settings(s: Settings):
    settings.update(s.model_dump())
    return settings


@router.post("/move")
def move(m: Move):
    p = m.position
    if settings["soft_limits"]:
        p = max(settings["left_limit"], min(settings["right_limit"], p))
    motor.send(f"MP {velocity_accel(settings['velocity'], settings['accel'])} P={p} G")
    return {"target": p}


@router.post("/jog")
def jog(j: Jog):
    if settings["soft_limits"]:  # jog toward the limit as a position move
        target = settings["right_limit"] if j.direction > 0 else settings["left_limit"]
        rpm = settings["fast_velocity"] if j.fast else settings["velocity"]
        motor.send(f"MP {velocity_accel(rpm, settings['accel'])} P={target} G")
    else:
        rpm = (settings["fast_velocity"] if j.fast else settings["velocity"]) * (1 if j.direction > 0 else -1)
        motor.send(f"MV {velocity_accel(rpm, settings['accel'])} G")
    return {"ok": True}


@router.post("/velocity")
def velocity(v: Velocity):
    motor.send(f"MV {velocity_accel(v.rpm, v.accel)} G")
    return {"ok": True}


@router.post("/stop")
def stop():          # decelerate to stop
    motor.send("X")
    return {"ok": True}


@router.post("/estop")
def estop():         # abrupt stop
    motor.send("S")
    return {"ok": True}


@router.post("/off")
def off():
    motor.send("OFF")
    return {"ok": True}


@router.post("/zero")
def zero():
    motor.send("O=0")
    return {"ok": True}


@router.post("/clear")
def clear():
    motor.send("ZS")
    return {"ok": True}


@router.get("/info")
def info():
    return {"model": MODEL, "address": motor.addr, "port": motor.port, "baud": motor.baud,
            "encoder_counts_per_rev": COUNTS_PER_REV,
            "firmware_reply": motor.send("RSP", reply=True)}


@router.post("/raw")
def raw(r: Raw):
    return {"reply": motor.send(r.command, reply=True)}
