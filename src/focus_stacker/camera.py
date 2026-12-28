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


class GpioInput:
    """A GPIO input, pulled toward its inactive level so an unplugged wire reads inactive."""

    def __init__(self, name: str, gpio: int, active_high: bool):
        from gpiozero import DigitalInputDevice  # only on the Pi

        self.name, self.gpio = name, gpio
        self._dev = DigitalInputDevice(gpio, pull_up=not active_high)

    @property
    def is_active(self) -> bool:
        return bool(self._dev.is_active)

    def close(self):
        self._dev.close()


class DummyInput:
    def __init__(self, name: str, gpio: int):
        self.name, self.gpio = name, gpio
        self.is_active = False

    def close(self):
        pass


class RedTriggerError(Exception):
    """The RED's record indicator didn't confirm a start or stop."""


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
    Without a tally this can only remember what it asked for, not see what the camera did. With
    one (an input reading the camera's Recording Indicator Out), each start and stop is checked,
    and a start is refused if the camera is already recording (in toggle mode, a pulse would stop it).
    """

    def __init__(self, trigger, mode: str = "toggle", pulse_s: float = 0.2, tally=None, wait_s: float = 1.5):
        self.trigger, self.mode, self.pulse_s = trigger, mode, pulse_s
        self.tally, self.wait_s = tally, wait_s
        self.lock = threading.Lock()
        self.recording = False
        self.started_at: float | None = None

    @property
    def camera_recording(self) -> bool | None:
        """What the camera's record indicator says, or None without a tally."""
        return None if self.tally is None else self.tally.is_active

    def start(self):
        with self.lock:
            if not self.recording:
                if self.mode == "toggle" and self.camera_recording:
                    raise RedTriggerError("The RED is already recording. Stop it on the camera first.")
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
        if self.tally is None:
            self.recording = record
            return
        end = time.monotonic() + self.wait_s
        while self.tally.is_active != record and time.monotonic() < end:
            time.sleep(0.01)
        self.recording = self.tally.is_active
        if self.recording != record:
            raise RedTriggerError(f"The RED didn't {'start' if record else 'stop'} recording: its record "
                                  f"indicator didn't change within {self.wait_s:g} s. Check the trigger "
                                  "wiring and that the camera's GPI is set to record start/stop.")

    def close(self):
        try:
            self.stop()
        finally:
            self.trigger.off()
            self.trigger.close()


def build():
    sony = SonyCamera(line("Sony focus", config.SONY_FOCUS_GPIO, config.SONY_FOCUS_ACTIVE_HIGH),
                      line("Sony shutter", config.SONY_SHUTTER_GPIO, config.SONY_SHUTTER_ACTIVE_HIGH))
    tally = None
    if config.RED_TALLY_GPIO is not None:
        tally = (GpioInput("RED tally", config.RED_TALLY_GPIO, config.RED_TALLY_ACTIVE_HIGH)
                 if config.HARDWARE == "gpio" else DummyInput("RED tally", config.RED_TALLY_GPIO))
    red = RedRecorder(line("RED record", config.RED_GPIO, config.RED_ACTIVE_HIGH),
                      config.RED_TRIGGER, config.RED_PULSE_S, tally, config.RED_TALLY_WAIT_S)
    return sony, red
