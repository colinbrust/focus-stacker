"""API request bodies."""
import re
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Position = Annotated[int, Field(ge=-2**31, lt=2**31)]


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


class Program(BaseModel):
    """Every interval_s, go to start then to stop. No new run begins after duration_s."""
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    name: str
    start: Position                     # counts
    stop: Position                      # counts
    velocity: float = Field(ge=0.01)    # RPM
    accel: float = Field(gt=0)          # rev/s²
    interval_s: float = Field(ge=0)     # start of one run to start of the next; 0 = back to back
    duration_s: float = Field(gt=0)

    @field_validator("name")
    @classmethod
    def _valid_name(cls, name: str) -> str:
        if not re.fullmatch(r"[\w-][\w -]{0,59}", name):
            raise ValueError("use 1 to 60 letters, numbers, spaces, - or _")
        return name

    @model_validator(mode="after")
    def _start_differs_from_stop(self):
        if self.start == self.stop:
            raise ValueError("start and stop must differ")
        return self
