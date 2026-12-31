"""API request bodies."""
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Position = Annotated[int, Field(ge=-2**31, lt=2**31)]


class Settings(BaseModel):
    """Slider settings."""
    velocity: float
    fast_velocity: float
    accel: float
    left_limit: int
    right_limit: int
    soft_limits: bool = True
    mm_per_rev: float = Field(0, ge=0)  # carriage travel per motor revolution; 0 = unknown


class RotatorSettings(BaseModel):
    velocity: float
    fast_velocity: float
    accel: float
    counts_per_rev: int = Field(gt=0)  # encoder counts for one full turn of the subject
    reverse: bool = False              # the page swaps clockwise and counter-clockwise


class Hold(BaseModel):
    on: bool  # True: the motor holds its position; False: drive off, turns freely by hand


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


class Assign(BaseModel):
    """Use the motor at device/address as the slider or the rotator; device None forgets it."""
    axis: Literal["slider", "rotator"]
    device: str | None = None
    address: int = Field(1, ge=1, le=120)


class Nudge(BaseModel):
    device: str
    address: int = Field(ge=1, le=120)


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


class _Shot(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class RotatorPlan(_Shot):
    """Turn the subject between slider passes.

    full: divisions passes evenly spread over 360°, starting wherever the rotator is.
    range: divisions passes from start_deg to stop_deg (both included), turning in direction.
    Angles are from the rotator's zero, as the page shows them (after Reverse direction).
    """
    mode: Literal["full", "range"] = "full"
    divisions: int = Field(1, ge=1, le=3600)  # number of passes; full: 1 = no turning, rotator not needed
    start_deg: float = Field(0, ge=0, le=360)
    stop_deg: float = Field(0, ge=0, le=360)
    direction: Literal[1, -1] = 1             # 1 = clockwise as the page shows it
    velocity: float = Field(5, gt=0)          # RPM
    accel: float = Field(10, gt=0)            # rev/s²
    settle_s: float = Field(1, ge=0, le=600)  # after each turn, before the next pass
    finish_revolution: bool = True            # after the last pass: full, turn on round; range, back to start

    @property
    def span_deg(self) -> float:
        """Degrees turned from the first pass to the last."""
        if self.mode == "full":
            return 360 - 360 / self.divisions
        diff = self.stop_deg - self.start_deg
        span = (self.direction * diff) % 360
        return 360.0 if span == 0 and diff != 0 else span  # 0 to 360: a full turn

    @property
    def uses_rotator(self) -> bool:
        return self.mode == "range" or self.divisions > 1

    @model_validator(mode="after")
    def _check_range(self):
        if self.mode == "range":
            if self.divisions < 2:
                raise ValueError("an angle range needs at least 1 step")
            if self.span_deg == 0:
                raise ValueError("start and end positions must differ")
        return self


class SmsShot(_Shot):
    """Shoot-move-shoot: a photo at each slider position, one pass per rotator division."""
    start: Position
    stop: Position
    step: int | None = Field(None, gt=0)          # counts between photos, or
    photos: int | None = Field(None, ge=2, le=100000)  # photos per pass, evenly spread
    include_stop: bool = True                     # with step: also shoot at stop if a step misses it
    velocity: float = Field(5, gt=0)              # RPM for the moves between photos
    accel: float = Field(10, gt=0)
    alternate: bool = False                       # every other pass runs stop to start
    return_velocity: float | None = Field(None, gt=0)  # RPM back to start (and to the first photo); None = velocity
    settle_s: float = Field(0.5, ge=0, le=600)    # after each move, before the photo
    focus_s: float = Field(0.5, ge=0, le=10)      # half-press before the shutter
    press_s: float = Field(0.5, ge=0.05, le=10)   # shutter held down
    after_s: float = Field(0.5, ge=0, le=600)     # after the photo, before the next move
    rotator: RotatorPlan = RotatorPlan()

    @model_validator(mode="after")
    def _check(self):
        if self.start == self.stop:
            raise ValueError("start and stop must differ")
        if (self.step is None) == (self.photos is None):
            raise ValueError("give either step or photos")
        return self


class ContinuousShot(_Shot):
    """Record while the slider moves at constant speed from start to stop, one pass per division."""
    start: Position
    stop: Position
    speed: float = Field(gt=0)                    # RPM while recording
    accel: float = Field(10, gt=0)                # rev/s², for speeding up and slowing down
    preroll_s: float = Field(0.5, ge=0, le=60)    # recording starts this long before start
    postroll_s: float = Field(0.5, ge=0, le=60)   # and stops this long after stop
    alternate: bool = True                        # every other pass runs stop to start
    return_velocity: float | None = Field(None, gt=0)  # RPM to the run-up before each pass; None = speed
    pause_s: float = Field(3, ge=0, le=600)       # after recording stops, before the next pass
    rotator: RotatorPlan = RotatorPlan()

    @model_validator(mode="after")
    def _check(self):
        if self.start == self.stop:
            raise ValueError("start and stop must differ")
        return self
