import json
import time

import pytest
from fastapi.testclient import TestClient

from focus_stacker import routes, runner as runner_module
from focus_stacker.app import app
from focus_stacker.programs import ProgramStore
from focus_stacker.simulator import SimMotor

PROGRAM = {"name": "Slow pass", "start": 0, "stop": 400, "velocity": 100, "accel": 10,
           "interval_s": 1, "duration_s": 1.5}
FAULT = 32 | 128  # position error, motor off


class FakeMotor(SimMotor):
    """Simulator that records commands and can fault, stall or garble its replies."""

    def __init__(self):
        super().__init__()
        self.log = []
        self.fault = self.stall = False
        self.garble = 0

    def _execute(self, c):
        self.log.append(c)
        if c == "RW" and self.garble:
            self.garble -= 1
            self.buf += b"??\r"
        elif c == "RW" and self.fault:
            self.buf += f"{FAULT}\r".encode()
        elif c == "RW" and self.stall:
            self.buf += b"0\r"
        elif c == "G" and self.stall:
            pass
        else:
            super()._execute(c)

    def _tick(self):
        if self.stall or self.fault:
            self.last = time.time()
        else:
            super()._tick()

    @property
    def moves(self):
        return self.log.count("G")


@pytest.fixture
def motor(monkeypatch, tmp_path):
    fake = FakeMotor()
    monkeypatch.setattr(routes.motor, "ser", fake)
    monkeypatch.setattr(routes, "store", ProgramStore(tmp_path / "programs.json"))
    routes.settings.update(soft_limits=True, left_limit=-100000, right_limit=100000)
    yield fake
    routes.runner.cancel()


@pytest.fixture
def client(motor):
    return TestClient(app)


def start(client, **changes):
    p = PROGRAM | changes
    assert client.post("/api/programs", json=p).status_code == 200
    return client.post(f"/api/programs/{p['name']}/start", json={})


def wait_for(condition, timeout=8):
    end = time.time() + timeout
    while not condition():
        assert time.time() < end, routes.runner.status()
        time.sleep(0.02)


def test_saved_as_json_and_deleted(client):
    assert client.get("/api/programs").json() == []
    client.post("/api/programs", json=PROGRAM)
    client.post("/api/programs", json=PROGRAM | {"stop": 500})  # same name overwrites
    data = json.loads(routes.store.path.read_text())
    assert data == {"Slow pass": {k: v for k, v in PROGRAM.items() if k != "name"} | {"stop": 500}}
    assert client.get("/api/programs").json() == [PROGRAM | {"stop": 500}]
    assert client.delete("/api/programs/Slow pass").status_code == 200
    assert client.delete("/api/programs/Slow pass").status_code == 404
    assert client.get("/api/programs").json() == []


@pytest.mark.parametrize("bad", [{"stop": 0}, {"velocity": 0}, {"velocity": -5}, {"accel": 0}, {"interval_s": -1},
                                 {"duration_s": 0}, {"name": ""}, {"name": "a/b"}, {"start": 2**31}])
def test_invalid_programs_rejected(client, bad):
    assert client.post("/api/programs", json=PROGRAM | bad).status_code == 422
    assert not routes.store.path.exists()


@pytest.mark.parametrize("text", ["{oops", "[]", '{"a": 1}', '{"a": {"start": 1}}'])
def test_broken_file_is_reported_and_kept(client, text):
    routes.store.path.write_text(text)
    r = client.get("/api/programs")
    assert r.status_code == 500 and "programs.json" in r.json()["detail"]
    assert client.post("/api/programs", json=PROGRAM).status_code == 500
    assert routes.store.path.read_text() == text


def test_runs_on_schedule_then_finishes(client, motor):
    assert start(client).status_code == 200
    wait_for(lambda: routes.runner.phase == "waiting")
    assert routes.runner.runs == 1
    wait_for(lambda: not routes.runner.running)
    s = routes.runner.status()
    assert (s["state"], s["runs"]) == ("finished", 2)
    assert [c for c in motor.log if c.startswith("P=")] == ["P=0", "P=400"] * 2
    assert int(motor.pos) == 400


@pytest.mark.parametrize("path,cmd", [("stop", "X"), ("estop", "S"), ("off", "OFF"), ("disconnect", "X")])
def test_stop_ends_program(client, motor, path, cmd):
    start(client, stop=50000)
    wait_for(lambda: motor.moves == 2)
    client.post(f"/api/{path}", json={})
    assert routes.runner.state == "stopped"
    time.sleep(0.5)
    assert motor.moves == 2 and [c for c in motor.log if c not in ("RP", "RW")][-1] == cmd


def test_fault_ends_program_without_another_move(client, motor):
    start(client, stop=50000)
    wait_for(lambda: motor.moves == 2)
    motor.fault = True
    wait_for(lambda: not routes.runner.running)
    assert routes.runner.state == "error" and "Excessive Position Error" in routes.runner.message
    time.sleep(0.5)
    assert motor.moves == 2 and "X" not in motor.log


def test_fault_while_waiting_ends_program(client, motor):
    start(client, interval_s=5, duration_s=60)
    wait_for(lambda: routes.runner.phase == "waiting")
    motor.fault = True
    wait_for(lambda: not routes.runner.running, timeout=2)
    assert routes.runner.state == "error" and motor.moves == 2


def test_motor_stopping_short_ends_program(client, motor, monkeypatch):
    monkeypatch.setattr(runner_module, "SETTLE_S", 0.3)
    start(client, stop=50000)
    wait_for(lambda: motor.moves == 2)
    motor.stall = True
    wait_for(lambda: not routes.runner.running)
    assert routes.runner.state == "error" and "short of 50000" in routes.runner.message
    assert motor.log[-1] == "X"


def test_garbled_replies(client, motor):
    start(client, stop=50000)
    wait_for(lambda: motor.moves == 2)
    motor.garble = 2
    time.sleep(1)
    assert routes.runner.running
    motor.garble = 100
    wait_for(lambda: not routes.runner.running)
    assert routes.runner.state == "error" and "X" in motor.log


def test_manual_commands_refused_while_running(client, motor):
    start(client, stop=50000)
    for path, body in [("move", {"position": 1}), ("jog", {"direction": 1}), ("velocity", {"rpm": 1, "accel": 1}),
                       ("zero", {}), ("clear", {}), ("raw", {"command": "RP"}), ("programs/Slow pass/start", {})]:
        assert client.post(f"/api/{path}", json=body).status_code == 409, path
    assert routes.runner.running
    client.post("/api/stop", json={})
    assert client.post("/api/move", json={"position": 1}).status_code == 200


def test_soft_limits(client, motor):
    routes.settings["right_limit"] = 300
    r = start(client)
    assert r.status_code == 409 and "outside the software limits" in r.json()["detail"]
    routes.settings["soft_limits"] = False
    assert start(client).status_code == 200


def test_not_connected(client, monkeypatch):
    monkeypatch.setattr(routes.motor, "ser", None)
    assert start(client).status_code == 409
    assert not routes.runner.running


def test_server_shutdown_stops_motor(motor, client):
    with TestClient(app) as c:
        start(c, stop=50000)
        wait_for(lambda: motor.moves == 2)
    assert routes.runner.state == "stopped" and motor.log[-1] == "X"
