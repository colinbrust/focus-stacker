"""Cameras on GPIO lines: a Sony fired through intervalometer relays, and a RED's record trigger.

The Sony steps are the same as photo-synthesizer's (app/hardware/shutter.py): half-press to
focus, press the shutter, then let go of both, even if something went wrong.
"""
import logging
import threading
import time

from . import config

log = logging.getLogger("focus_stacker.camera")


class DummyLine:
    """Stands in for a GPIO line: logs, and remembers what it did (for tests)."""

    def __init__(self, name: str, gpio: int):
        self.name, self.gpio = name, gpio
        self.is_on = False
        self.history: list[tuple[float, bool]] = []

    def on(self):
        self._set(True)

    def off(self):
        self._set(False)

    def _set(self, value: bool):
        self.is_on = value
        self.history.append((time.monotonic(), value))
        log.info("[dummy] %s (GPIO %s) %s", self.name, self.gpio, "ON" if value else "OFF")

    def close(self):
        pass


class GpioLine:
    def __init__(self, name: str, gpio: int, active_high: bool):
        from gpiozero import OutputDevice  # only on the Pi

        self.name, self.gpio = name, gpio
        self._dev = OutputDevice(gpio, active_high=active_high, initial_value=False)

    @property
    def is_on(self) -> bool:
        return bool(self._dev.value)

    def on(self):
        self._dev.on()

    def off(self):
        self._dev.off()

    def close(self):
        self._dev.off()
        self._dev.close()


def line(name: str, gpio: int, active_high: bool):
    return GpioLine(name, gpio, active_high) if config.HARDWARE == "gpio" else DummyLine(name, gpio)


class SonyCamera:
    def __init__(self, focus, shutter):
        self.focus, self.shutter = focus, shutter
        self.lock = threading.Lock()
        self.photos = 0

    def capture(self, focus_s: float, press_s: float):
        """Take one photo. Blocks for focus_s + press_s."""
        with self.lock:
            try:
                self.focus.on()
                time.sleep(focus_s)
                self.shutter.on()
                time.sleep(press_s)
            finally:
                self.shutter.off()
                self.focus.off()
            self.photos += 1

    def close(self):
        self.shutter.off()
        self.focus.off()
        self.shutter.close()
        self.focus.close()


class RedRecorder:
    """Starts and stops recording through one line into the camera's GPI.

    toggle: each pulse starts or stops recording (the camera's GPI set to record toggle).
    hold: the line is on for as long as the camera should record.
    In toggle mode this can only remember what it asked for, not see what the camera did.
    """

    def __init__(self, trigger, mode: str = "toggle", pulse_s: float = 0.2):
        self.trigger, self.mode, self.pulse_s = trigger, mode, pulse_s
        self.lock = threading.Lock()
        self.recording = False
        self.started_at: float | None = None

    def start(self):
        with self.lock:
            if not self.recording:
                self._switch(True)
                self.started_at = time.monotonic()

    def stop(self):
        with self.lock:
            if self.recording:
                self._switch(False)
                self.started_at = None

    def _switch(self, record: bool):
        if self.mode == "hold":
            self.trigger.on() if record else self.trigger.off()
        else:
            try:
                self.trigger.on()
                time.sleep(self.pulse_s)
            finally:
                self.trigger.off()
        self.recording = record

    def close(self):
        try:
            self.stop()
        finally:
            self.trigger.off()
            self.trigger.close()


def build():
    sony = SonyCamera(line("Sony focus", config.SONY_FOCUS_GPIO, config.SONY_FOCUS_ACTIVE_HIGH),
                      line("Sony shutter", config.SONY_SHUTTER_GPIO, config.SONY_SHUTTER_ACTIVE_HIGH))
    red = RedRecorder(line("RED record", config.RED_GPIO, config.RED_ACTIVE_HIGH),
                      config.RED_TRIGGER, config.RED_PULSE_S)
    return sony, red
