import time

import pytest
from fastapi.testclient import TestClient

from focus_stacker import routes
from focus_stacker.app import app
from focus_stacker.runner import LIMIT_MARGIN
from focus_stacker.simulator import SimMotor

STOPS = (-1000, 1500)
FAULT = 32 | 128  # position error, motor off


class RailMotor(SimMotor):
    """Simulator with hard stops that records commands and when it first pressed on a stop."""

    def __init__(self, stops=STOPS):
        super().__init__(stops=stops)
        self.log = []
        self.fault = False
        self.hit_at = None      # when the carriage reached the stop currently pushed on
        self.pushed_s = []      # how long it pushed on each stop before the motor was turned off

    def _tick(self):
        super()._tick()
        if self.on and self.vel and self.mode == "V" and self.pos in self.stops and self.hit_at is None:
            self.hit_at = time.time()

    def _execute(self, c):
        self.log.append(c)
        if c == "RW" and self.fault:
            self.buf += f"{FAULT}\r".encode()
            return
        if c == "OFF" and self.hit_at is not None:
            self.pushed_s.append(time.time() - self.hit_at)
        if c == "G":
            self.hit_at = None
        super()._execute(c)

    def commands(self):
        return [c for c in self.log if c not in ("RP", "RW")]


@pytest.fixture
def motor(monkeypatch):
    fake = RailMotor()
    monkeypatch.setattr(routes.motor, "ser", fake)
    for k, v in dict(velocity=60.0, accel=100.0, left_limit=-100000, right_limit=100000).items():
        monkeypatch.setitem(routes.settings, k, v)
    yield fake
    routes.runner.cancel()


@pytest.fixture
def client(motor):
    return TestClient(app)


def wait_for(condition, timeout=8):
    end = time.time() + timeout
    while not condition():
        assert time.time() < end, routes.runner.status()
        time.sleep(0.02)


def test_finds_both_stops_and_sets_limits(client, motor):
    r = client.post("/api/find-limits", json={})
    assert r.status_code == 200 and r.json()["name"] == "Find limits"
    wait_for(lambda: not routes.runner.running)
    s = routes.runner.status()
    assert s["state"] == "finished", s
    # Renumbered at the motor end: the limit there is 0, the far one the length less both margins
    length = STOPS[1] - STOPS[0]
    right = length - 2 * LIMIT_MARGIN
    assert (routes.settings["left_limit"], routes.settings["right_limit"]) == (0, right)
    assert s["message"].startswith(f"Limits set to 0 and {right}. The hard stops are at {-LIMIT_MARGIN} and "
                                   f"{right + LIMIT_MARGIN}, {length} counts apart (motor end: ")
    # On a rigid stop either of the quick checks may see it first
    assert "fell behind" not in s["message"]
    assert motor.stops == (-LIMIT_MARGIN, right + LIMIT_MARGIN)
    assert abs(motor.pos - right) <= 50  # backed off the far stop
    assert motor.commands().count("OFF") == 2 and f"O={-LIMIT_MARGIN}" in motor.commands()
    # Turned off soon after position stopped changing: 0.1 s window plus the time between reads
    assert len(motor.pushed_s) == 2 and max(motor.pushed_s) < 0.25, motor.pushed_s


class SpringyRail(RailMotor):
    """The carriage stops at the stop, but the shaft keeps turning at `creep` of its speed
    (a coupling or belt winding up), which is what the motor's encoder sees."""

    def __init__(self, creep):
        super().__init__()
        self.creep = creep

    def _tick(self):
        prev, (lo, hi) = self.pos, self.stops
        self.stops = None
        SimMotor._tick(self)
        self.stops = (lo, hi)
        for edge, past in ((lo, lambda p: p < lo), (hi, lambda p: p > hi)):
            if past(self.pos):
                start = prev if past(prev) else edge
                self.pos = start + (self.pos - start) * self.creep
                if self.hit_at is None and self.on and self.vel:
                    self.hit_at = time.time()

    def _execute(self, c):
        super()._execute(c)
        if c == "OFF":  # let go: the wind-up springs back
            self.pos = max(self.stops[0], min(self.stops[1], self.pos))


@pytest.mark.parametrize("creep,reasons", [(0.6, ["slowed down"]), (0.9, ["slowed down", "fell behind"])])
def test_springy_drive_train(monkeypatch, creep, reasons):
    fake = SpringyRail(creep)
    monkeypatch.setattr(routes.motor, "ser", fake)
    for k, v in dict(velocity=60.0, accel=100.0, left_limit=-100000, right_limit=100000).items():
        monkeypatch.setitem(routes.settings, k, v)
    client = TestClient(app)
    try:
        client.post("/api/find-limits", json={})
        wait_for(lambda: not routes.runner.running, timeout=15)
        assert routes.runner.state == "finished", routes.runner.status()
        assert routes.settings["right_limit"] == STOPS[1] - STOPS[0] - 2 * LIMIT_MARGIN
        # 90% is close to the 80% line, so timing decides which of the two sees it first
        assert any(f"motor end: {r}" in routes.runner.message for r in reasons), routes.runner.message
        # The position error grows at (1 - creep) of 2000 counts/s, so a 1000-count error limit
        # in the motor would trip after 1000 / ((1 - creep) * 2000) s. Stop well before that.
        trip_s = 1000 / ((1 - creep) * 2000)
        assert max(fake.pushed_s) < trip_s / 2, (fake.pushed_s, trip_s)
    finally:
        routes.runner.cancel()


def test_fault_message_says_where(client, motor):
    client.post("/api/find-limits", json={})
    wait_for(lambda: motor.pos < -100)
    motor.fault = True
    wait_for(lambda: not routes.runner.running)
    assert "while seeking motor end, near" in routes.runner.message


def test_already_at_motor_end(client, motor):
    motor.pos = motor.target = STOPS[0]
    t = time.time()
    client.post("/api/find-limits", json={})
    wait_for(lambda: motor.commands().count("OFF") == 1)
    assert time.time() - t < 0.4  # first read waits 0.1 s, then the 0.1 s window
    wait_for(lambda: not routes.runner.running)
    assert routes.runner.state == "finished"


def test_stop_cancels_without_changing_limits(client, motor):
    client.post("/api/find-limits", json={})
    wait_for(lambda: motor.pos < -100)
    client.post("/api/stop", json={})
    assert routes.runner.state == "stopped"
    time.sleep(0.3)
    assert motor.commands()[-1] == "X" and "OFF" not in motor.commands()
    assert routes.settings["left_limit"] == -100000


def test_motor_end_already_positive(client, motor):
    """However the motor was numbered before, the motor end comes out as 0."""
    motor.pos = motor.target = 50000
    motor.stops = (49000, 51500)
    client.post("/api/find-limits", json={})
    wait_for(lambda: not routes.runner.running)
    assert (routes.settings["left_limit"], routes.settings["right_limit"]) == (0, 2100)


def test_broken_limits_do_not_matter(client, motor):
    """Limits reversed and the carriage far outside them: it still just drives to each stop."""
    routes.settings.update(left_limit=-2000, right_limit=-9000)
    motor.pos = motor.target = -30000
    motor.stops = (-31000, -28500)
    client.post("/api/find-limits", json={})
    wait_for(lambda: not routes.runner.running)
    assert routes.runner.state == "finished", routes.runner.status()
    assert (routes.settings["left_limit"], routes.settings["right_limit"]) == (0, 2100)


def test_fault_ends_without_another_move(client, motor):
    client.post("/api/find-limits", json={})
    wait_for(lambda: motor.pos < -100)
    motor.fault = True
    wait_for(lambda: not routes.runner.running)
    assert routes.runner.state == "error" and "Excessive Position Error" in routes.runner.message
    time.sleep(0.3)
    assert motor.commands().count("G") == 1 and routes.settings["left_limit"] == -100000


def test_stops_too_close_together(client, motor, monkeypatch):
    monkeypatch.setattr(motor, "stops", (-100, 100))
    client.post("/api/find-limits", json={})
    wait_for(lambda: not routes.runner.running)
    assert routes.runner.state == "error" and "only 200 counts apart" in routes.runner.message
    assert (routes.settings["left_limit"], routes.settings["right_limit"]) == (0, 100000)


def test_manual_commands_refused_while_finding(client, motor):
    client.post("/api/find-limits", json={})
    r = client.post("/api/move", json={"position": 0})
    assert r.status_code == 409 and "Find limits" in r.json()["detail"]
    assert client.post("/api/find-limits", json={}).status_code == 409
    client.post("/api/stop", json={})


@pytest.mark.parametrize("velocity,accel", [(1, 100), (0, 100), (61, 100), (60, 0.5), (60, 0)])
def test_rejects_unusable_speeds(client, motor, velocity, accel):
    routes.settings.update(velocity=velocity, accel=accel)
    assert client.post("/api/find-limits", json={}).status_code == 409
    assert not routes.runner.running and motor.commands() == []
