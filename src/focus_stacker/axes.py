"""A motor together with its settings."""
from dataclasses import dataclass

from .motor import Motor


@dataclass
class Axis:
    key: str        # "slider" or "rotator"
    motor: Motor
    settings: dict

    @property
    def label(self) -> str:
        return self.motor.name
