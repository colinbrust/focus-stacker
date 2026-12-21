"""API request bodies."""
from pydantic import BaseModel


class Settings(BaseModel):
    velocity: float
    fast_velocity: float
    accel: float
    left_limit: int
    right_limit: int
    soft_limits: bool = True


class Move(BaseModel):
    position: int


class Jog(BaseModel):
    direction: int  # -1 or 1
    fast: bool = False


class Velocity(BaseModel):
    rpm: float
    accel: float


class Raw(BaseModel):
    command: str
