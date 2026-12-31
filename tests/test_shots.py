import time

import pytest
from fastapi.testclient import TestClient

from focus_stacker import routes
from focus_stacker.app import app
from focus_stacker.camera import DummyLine, RedRecorder, SonyCamera
from focus_stacker.schemas import RotatorPlan, SmsShot
from focus_stacker.shots import rotation_targets, sms_positions
from focus_stacker.simulator import SimMotor

FAST = {"settle_s": 0, "focus_s": 0, "press_s": 0.05, "after_s": 0, "velocity": 300, "accel": 1000}
ROT = {"divisions": 3, "velocity": 300, "accel": 1000, "settle_s": 0}


class LoggingSim(SimMotor):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.log = []
        self.fault = False

    def _execute(self, c):
        self.log.append(c)
        if c == "RW" and self.fault:
            self.buf += b"160\r"
            return
        super()._execute(c)


class PosLine(DummyLine):
    """Records where the slider was each time the line switched on."""

    def __init__(self, name, sim):
        super().__init__(name, 0)
        self.sim, self.at = sim, []

    def on(self):
        self.at.append(int(self.sim.pos))
        super().on()


@pytest.fixture
def rig(monkeypatch):
    slide, rot = LoggingSim(), LoggingSim()
    monkeypatch.setattr(routes.motor, "ser", slide)
    monkeypatch.setattr(routes.rotator_motor, "ser", rot)
    for k, v in dict(soft_limits=True, left_limit=-100000, right_limit=100000).items():
        monkeypatch.setitem(routes.settings, k, v)
    monkeypatch.setitem(routes.rotator_settings, "counts_per_rev", 3000)
    sony = SonyCamera(DummyLine("focus", 0), PosLine("shutter", slide))
    red = RedRecorder(PosLine("red", slide), "toggle", 0.02)
    monkeypatch.setattr(routes, "sony", sony)
    monkeypatch.setattr(routes, "red", red)
    yield {"slider": slide, "rotator": rot, "sony": sony, "red": red}
    routes.runner.cancel()


@pytest.fixture
def client(rig):
    return TestClient(app)


def wait_for(condition, timeout=15):
    end = time.time() + timeout
    while not condition():
        assert time.time() < end, routes.runner.status()
        time.sleep(0.02)


def finished():
    wait_for(lambda: not routes.runner.running)
    s = routes.runner.status()
    assert s["state"] == "finished", s
    return s


# Planning

@pytest.mark.parametrize("changes,expected", [
    ({"step": 300}, [0, 300, 600, 900, 1000]),
    ({"step": 300, "include_stop": False}, [0, 300, 600, 900]),
    ({"step": 250}, [0, 250, 500, 750, 1000]),
    ({"photos": 3}, [0, 500, 1000]),
    ({"photos": 4, "start": 1000, "stop": 0}, [1000, 667, 333, 0]),
])
def test_sms_positions(changes, expected):
    assert sms_positions(SmsShot(**({"start": 0, "stop": 1000} | changes))) == expected


def test_rotation_targets():
    assert rotation_targets(100, 3000, RotatorPlan(divisions=4)) == [100, 850, 1600, 2350, 3100]
    assert rotation_targets(0, 1000, RotatorPlan(divisions=3, direction=-1)) == [0, -333, -667, -1000]
    assert rotation_targets(0, 1000, RotatorPlan(divisions=3, finish_revolution=False)) == [0, 333, 667, 667]


@pytest.mark.parametrize("body,detail", [
    ({"start": 0, "stop": 1000}, "either step or photos"),
    ({"start": 0, "stop": 1000, "step": 5, "photos": 3}, "either step or photos"),
    ({"start": 5, "stop": 5, "step": 1}, "must differ"),
])
def test_sms_invalid(client, body, detail):
    r = client.post("/api/shots/sms/plan", json=body)
    assert r.status_code == 422 and detail in str(r.json())


def test_sms_plan_limits_and_counts(client):
    r = client.post("/api/shots/sms/plan", json={"start": 0, "stop": 1000, "step": 300, "rotator": {"divisions": 8}})
    p = r.json()
    assert (p["photos_per_pass"], p["passes"], p["photos"], p["degrees_per_pass"]) == (5, 8, 40, 45)
    assert (p["step_min"], p["step_max"]) == (100, 300) and p["estimate_s"] > 0
    routes.settings["right_limit"] = 900
    r = client.post("/api/shots/sms/plan", json={"start": 0, "stop": 1000, "step": 300})
    assert r.status_code == 422 and "outside the slider limits" in r.json()["detail"]
    r = client.post("/api/shots/sms/plan", json={"start": 0, "stop": 3, "photos": 10})
    assert r.status_code == 422 and "need at least 9 counts" in r.json()["detail"]


def test_continuous_plan_needs_room_to_speed_up(client):
    shot = {"start": 0, "stop": 4000, "speed": 60, "accel": 10, "preroll_s": 0.2, "postroll_s": 0.2}
    p = client.post("/api/shots/continuous/plan", json=shot).json()
    # 2000 counts/s, 100 counts to speed up, 0.2 s pre-roll and 0.1 s margin
    assert (p["runup_counts"], p["run_from"], p["run_to"]) == (100, -700, 4700)
    assert (p["record_from"], p["record_to"]) == (-400, 4400) and p["record_s"] == pytest.approx(2.4)
    routes.settings["left_limit"] = -500
    r = client.post("/api/shots/continuous/plan", json=shot)
    assert r.status_code == 422 and "700 counts before start" in r.json()["detail"]


# Shoot-move-shoot

def test_sms_runs_every_pass(client, rig):
    shot = FAST | {"start": 0, "stop": 1000, "step": 500, "alternate": True, "rotator": ROT}
    assert client.post("/api/shots/sms/start", json=shot).status_code == 200
    s = finished()
    assert (s["done"], s["total"], s["unit"]) == (9, 9, "photos")
    assert rig["sony"].shutter.at == [0, 500, 1000, 1000, 500, 0, 0, 500, 1000]
    turns = [c for c in rig["rotator"].log if c.startswith("P=")]
    assert turns == ["P=1000", "P=2000", "P=3000"]  # two turns, then on to a full revolution
    assert not rig["sony"].focus.is_on and not rig["sony"].shutter.is_on


def test_sms_returns_to_start_without_alternate(client, rig):
    shot = FAST | {"start": 0, "stop": 1000, "photos": 2, "rotator": ROT | {"divisions": 2}}
    client.post("/api/shots/sms/start", json=shot)
    finished()
    assert rig["sony"].shutter.at == [0, 1000, 0, 1000]


def test_sms_without_rotator(client, rig, monkeypatch):
    monkeypatch.setattr(routes.rotator_motor, "ser", None)
    shot = FAST | {"start": 0, "stop": 1000, "photos": 3}
    r = client.post("/api/shots/sms/start", json=shot | {"rotator": ROT})
    assert r.status_code == 409 and "Rotator is not connected" in r.json()["detail"]
    assert client.post("/api/shots/sms/start", json=shot).status_code == 200
    finished()
    assert rig["sony"].photos == 3


def test_sms_fault_ends_without_another_photo(client, rig):
    shot = FAST | {"start": 0, "stop": 50000, "photos": 3}
    client.post("/api/shots/sms/start", json=shot)
    wait_for(lambda: rig["sony"].photos == 1)
    rig["slider"].fault = True
    wait_for(lambda: not routes.runner.running)
    assert routes.runner.state == "error" and "Slider fault" in routes.runner.message
    assert rig["sony"].photos == 1


def test_manual_commands_refused_during_shot(client, rig):
    client.post("/api/shots/sms/start", json=FAST | {"start": 0, "stop": 50000, "photos": 2, "rotator": ROT})
    for path in ("move", "rotator/move"):
        assert client.post(f"/api/{path}", json={"position": 1}).status_code == 409
    assert client.post("/api/camera/sony/test").status_code == 409
    client.post("/api/stop", json={})
    for m in ("slider", "rotator"):
        assert [c for c in rig[m].log if c not in ("RP", "RW")][-1] == "X"


# Continuous

CONT = {"start": 0, "stop": 4000, "speed": 60, "accel": 10, "preroll_s": 0.2, "postroll_s": 0.2, "pause_s": 0}


def test_continuous_records_only_at_full_speed(client, rig):
    shot = CONT | {"rotator": ROT | {"divisions": 2}}
    assert client.post("/api/shots/continuous/start", json=shot).status_code == 200
    s = finished()
    assert (s["done"], s["total"]) == (2, 2)
    on_at = rig["red"].trigger.at
    assert len(on_at) == 4 and not rig["red"].recording  # start and stop pulse, per pass
    # Within ~one read of the marks: -400 and 4400 going out, 4400 and -400 coming back
    for got, want in zip(on_at, [-400, 4400, 4400, -400]):
        assert abs(got - want) < 250, on_at
    # Run-up starts 700 counts out, so the marks are past the 100 counts it takes to reach speed
    # (the second pass's run-up move is already where it should be)
    assert [c for c in rig["slider"].log if c.startswith("P=")] == ["P=-700", "P=4700", "P=4700", "P=-700"]
    assert "2 pass(es) recorded" in s["message"]


def test_stop_during_recording_stops_the_camera(client, rig):
    client.post("/api/shots/continuous/start", json=CONT | {"stop": 40000})
    wait_for(lambda: rig["red"].recording)
    client.post("/api/stop", json={})
    wait_for(lambda: not rig["red"].recording, timeout=2)
    assert routes.runner.state == "stopped"


def test_fault_during_recording_stops_the_camera(client, rig):
    client.post("/api/shots/continuous/start", json=CONT | {"stop": 40000})
    wait_for(lambda: rig["red"].recording)
    rig["slider"].fault = True
    wait_for(lambda: not routes.runner.running)
    assert routes.runner.state == "error" and not rig["red"].recording


def test_rotator_test_turns_through_the_passes(client, rig):
    rig["rotator"].pos = rig["rotator"].target = 100
    r = client.post("/api/rotator/test", json=ROT | {"divisions": 4, "direction": -1})
    assert r.status_code == 200, r.json()
    s = finished()
    assert s["done"] == 4 and "4 passes, 90° apart" in s["message"]
    turns = [c for c in rig["rotator"].log if c.startswith("P=")]
    assert turns == ["P=-650", "P=-1400", "P=-2150", "P=-2900"]  # 3000 counts per turn, from 100
    assert not any(c.startswith("P=") for c in rig["slider"].log)


def test_rotator_test_needs_two_passes(client, rig):
    r = client.post("/api/rotator/test", json=ROT | {"divisions": 1})
    assert r.status_code == 409 and "2 passes" in r.json()["detail"]


def test_hold_off_and_on_without_moving(client, rig):
    rot = rig["rotator"]
    rot.pos, rot.target = 500, 900  # an old target it must not head back to
    assert client.post("/api/rotator/hold", json={"on": False}).status_code == 200
    assert rot.log[-1] == "OFF" and client.get("/api/status").json()["rotator"]["flags"]["Motor (Drive) Off"]
    assert client.post("/api/rotator/hold", json={"on": True}).status_code == 200
    assert "P=500" in rot.log and rot.target == 500 and rot.on


def test_reverse_is_kept_in_settings(client, rig, monkeypatch):
    monkeypatch.setitem(routes.rotator_settings, "reverse", False)
    body = {"velocity": 5, "fast_velocity": 60, "accel": 10, "counts_per_rev": 180000, "reverse": True}
    assert client.post("/api/rotator/settings", json=body).json()["reverse"] is True
    assert client.get("/api/rotator/settings").json()["counts_per_rev"] == 180000


class FakeRed(DummyLine):
    """The trigger line into a RED that toggles recording on each pulse, and its record indicator."""

    def __init__(self, works=True):
        super().__init__("red", 0)
        self.works, self.is_active = works, False

    def off(self):
        if self.is_on and self.works:
            self.is_active = not self.is_active  # the camera acts when the closure ends
        super().off()


def test_tally_confirms_start_and_stop():
    cam = FakeRed()
    red = RedRecorder(cam, "toggle", 0.01, tally=cam, wait_s=0.2)
    red.start()
    assert red.recording and red.camera_recording
    red.stop()
    assert not red.recording and not red.camera_recording


def test_tally_reports_a_camera_that_did_not_start():
    from focus_stacker.camera import RedTriggerError
    cam = FakeRed(works=False)
    red = RedRecorder(cam, "toggle", 0.01, tally=cam, wait_s=0.1)
    with pytest.raises(RedTriggerError, match="didn't start"):
        red.start()
    assert not red.recording
    red.stop()  # nothing to stop: no pulse
    assert sum(1 for _, on in cam.history if on) == 1


def test_already_recording_camera_is_not_toggled_off(client, rig, monkeypatch):
    cam = FakeRed()
    cam.is_active = True
    monkeypatch.setattr(routes, "red", RedRecorder(cam, "toggle", 0.01, tally=cam, wait_s=0.1))
    r = client.post("/api/shots/continuous/start", json=CONT)
    assert r.status_code == 409 and "already recording" in r.json()["detail"]
    assert client.post("/api/camera/red/start", json={}).status_code == 502
    assert not any(on for _, on in cam.history)


def test_continuous_job_stops_when_the_camera_does_not_record(client, rig, monkeypatch):
    cam = FakeRed(works=False)
    monkeypatch.setattr(routes, "red", RedRecorder(cam, "toggle", 0.01, tally=cam, wait_s=0.1))
    assert client.post("/api/shots/continuous/start", json=CONT).status_code == 200
    wait_for(lambda: not routes.runner.running)
    s = routes.runner.status()
    assert s["state"] == "error" and "didn't start recording" in s["message"], s


class SpeedLog(LoggingSim):
    """Records the speed (V=) each move target (P=) was sent with."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.moves = []

    def _execute(self, c):
        if c.startswith("P="):
            self.moves.append((int(c[2:]), self.v))
        super()._execute(c)


def test_sms_returns_to_start_at_return_speed(client, rig, monkeypatch):
    from focus_stacker.protocol import V_PER_RPM
    slide = SpeedLog()
    monkeypatch.setattr(routes.motor, "ser", slide)
    shot = FAST | {"start": 0, "stop": 1000, "photos": 3, "velocity": 100, "return_velocity": 400,
                   "rotator": ROT | {"divisions": 2}}
    assert client.post("/api/shots/sms/start", json=shot).status_code == 200
    finished()
    rpm = [(p, round(v / V_PER_RPM)) for p, v in slide.moves]
    assert rpm == [(0, 400), (500, 100), (1000, 100), (0, 400), (500, 100), (1000, 100)]


def test_continuous_goes_to_the_run_up_at_return_speed(client, rig, monkeypatch):
    from focus_stacker.protocol import V_PER_RPM
    slide = SpeedLog()
    monkeypatch.setattr(routes.motor, "ser", slide)
    shot = CONT | {"alternate": False, "return_velocity": 300, "rotator": ROT | {"divisions": 2}}
    plan = client.post("/api/shots/continuous/plan", json=shot).json()
    slow = client.post("/api/shots/continuous/plan", json=shot | {"return_velocity": None}).json()
    assert plan["estimate_s"] < slow["estimate_s"]
    assert client.post("/api/shots/continuous/start", json=shot).status_code == 200
    finished()
    rpm = [(p, round(v / V_PER_RPM)) for p, v in slide.moves]
    assert rpm == [(plan["run_from"], 300), (plan["run_to"], 60)] * 2


def test_angle_range_targets():
    r = RotatorPlan(mode="range", start_deg=17, stop_deg=126, divisions=5)
    # 3600 counts per turn: 10 counts a degree; 109° in 4 steps of 27.25°
    assert rotation_targets(0, 3600, r) == [170, 442, 715, 988, 1260, 170]
    # Two turns further on, it uses the start angle on the turn it is on, not two turns back
    assert rotation_targets(7300, 3600, r)[0] == 7370
    # Counter-clockwise from 126° to 17° is 109°; clockwise the same way round is 251°
    ccw = RotatorPlan(mode="range", start_deg=126, stop_deg=17, divisions=2, direction=-1, finish_revolution=False)
    assert rotation_targets(0, 3600, ccw) == [1260, 170, 170]
    cw = RotatorPlan(mode="range", start_deg=126, stop_deg=17, divisions=2, finish_revolution=False)
    assert rotation_targets(0, 3600, cw) == [1260, 3770, 3770]
    # Across zero: 350° to 10° clockwise is 20°
    assert rotation_targets(0, 3600, RotatorPlan(mode="range", start_deg=350, stop_deg=10, divisions=3))[:3] == [-100, 0, 100]
    # Reverse direction flips the counts, not the angles
    assert rotation_targets(0, 3600, r, reverse=True)[:2] == [-170, -442]


def test_angle_range_must_be_a_range():
    for bad in ({"start_deg": 40, "stop_deg": 40, "divisions": 3}, {"start_deg": 0, "stop_deg": 90, "divisions": 1}):
        with pytest.raises(ValueError):
            RotatorPlan(mode="range", **bad)


def test_sms_over_an_angle_range(client, rig, monkeypatch):
    monkeypatch.setitem(routes.rotator_settings, "counts_per_rev", 3600)
    rig["rotator"].pos = rig["rotator"].target = 3700  # one turn plus 10°
    rot = ROT | {"mode": "range", "start_deg": 17, "stop_deg": 126, "divisions": 3, "finish_revolution": False}
    plan = client.post("/api/shots/sms/plan", json=FAST | {"start": 0, "stop": 1000, "photos": 2, "rotator": rot}).json()
    assert (plan["passes"], plan["degrees_per_pass"], plan["span_deg"]) == (3, 54.5, 109)
    assert client.post("/api/shots/sms/start", json=FAST | {"start": 0, "stop": 1000, "photos": 2, "rotator": rot}).status_code == 200
    s = finished()
    assert s["done"] == 6
    turns = [c for c in rig["rotator"].log if c.startswith("P=")]
    assert turns == ["P=3770", "P=4315", "P=4860"]  # to 17° first, then 71.5° and 126°


def test_zero_to_360_is_a_full_turn():
    r = RotatorPlan(mode="range", start_deg=0, stop_deg=360, divisions=5, finish_revolution=False)
    assert r.span_deg == 360
    assert rotation_targets(0, 3600, r) == [0, 900, 1800, 2700, 3600, 3600]
