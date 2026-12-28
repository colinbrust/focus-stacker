import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from focus_stacker import config, devices as devices_module, motor as motor_module, routes
from focus_stacker.app import app
from focus_stacker.devices import DeviceStore, find_adapter
from focus_stacker.simulator import SimMotor


class BusMotor(SimMotor):
    """Like a SmartMotor on RS-232: a reset (Z) clears its address, SADDR sets it."""

    def __init__(self, addr=1):
        super().__init__()
        self.addr = addr
        self.log = []
        self.faulted = False

    def _execute(self, c):
        self.log.append(c)
        if c == "RW" and self.faulted:
            self.buf += b"160\r"  # position error, drive off
            return
        if c == "Z":
            self.faulted = False
            self.addr = 0
        if c.startswith("SADDR"):
            self.addr = int(c[5:])
        super()._execute(c)


class FakeBus:
    """An RS-232 port. An address byte picks which motors listen: their own address, or 0 for all.
    A motor without an address (0) only obeys commands sent to all."""

    def __init__(self, motors: dict[int, BusMotor]):
        self.motors, self.current, self.buf = motors, None, b""

    def write(self, data: bytes):
        while data and data[0] >= 128:
            self.current, data = data[0] - 128, data[1:]
        if not data or self.current is None:
            return
        for m in set(self.motors.values()):
            if self.current == 0 or (m.addr == self.current and m.addr != 0) or getattr(m, "any_address", False):
                m.write(data)
                self.buf += m.buf
                m.buf = b""

    def read(self, n=1):
        time.sleep(0.005)
        out, self.buf = self.buf, b""
        return out

    @property
    def in_waiting(self):
        return len(self.buf)

    def reset_input_buffer(self):
        self.buf = b""

    def close(self):
        pass


def port(device, serial, location):
    return SimpleNamespace(device=device, serial_number=serial, location=location, vid=0x0403, pid=0x6001,
                           description=f"FT232R {serial}")


@pytest.fixture
def rig(monkeypatch, tmp_path):
    slide, rot = BusMotor(), BusMotor()
    buses = {"/dev/ttyUSB0": FakeBus({1: slide}), "/dev/ttyUSB1": FakeBus({1: rot})}
    ports = [port("/dev/ttyUSB0", "A1", "1-1.1"), port("/dev/ttyUSB1", "B2", "1-1.2")]
    monkeypatch.setattr(motor_module.serial, "Serial", lambda device, baud, timeout: buses[device])
    monkeypatch.setattr(devices_module.list_ports, "comports", lambda: ports)
    monkeypatch.setattr(config, "SIMULATED", False)
    monkeypatch.setattr(routes, "devices", DeviceStore(tmp_path / "devices.json"))
    monkeypatch.setattr(routes, "RESET_WAIT_S", 1.0)
    monkeypatch.setattr(motor_module, "BOOT_S", 0.05)
    for m in (routes.motor, routes.rotator_motor):
        monkeypatch.setattr(m, "port", "/dev/nothing")
    yield SimpleNamespace(slide=slide, rot=rot, buses=buses, ports=ports)
    for m in (routes.motor, routes.rotator_motor):
        m.disconnect()


@pytest.fixture
def client(rig):
    return TestClient(app)


def test_detect_finds_both_and_assignments_survive_renumbering(client, rig):
    r = client.post("/api/detect", json={}).json()
    assert [(m["device"], m["address"], m["assigned"]) for m in r["motors"]] == [
        ("/dev/ttyUSB0", 1, "slider"), ("/dev/ttyUSB1", 1, "rotator")]
    assert "Nudge" in r["message"]  # a guess: the user checks which is which
    assert client.post("/api/nudge", json={"device": "/dev/ttyUSB1", "address": 1}).status_code == 200
    assert "P=60" in rig.rot.log and "P=60" not in rig.slide.log
    client.post("/api/assign", json={"axis": "slider", "device": "/dev/ttyUSB0", "address": 1})
    client.post("/api/assign", json={"axis": "rotator", "device": "/dev/ttyUSB1", "address": 1})
    saved = routes.devices.load()
    assert saved["slider"]["serial_number"] == "A1" and saved["rotator"]["serial_number"] == "B2"

    # Next boot, Linux numbers the adapters the other way round
    rig.ports[0].device, rig.ports[1].device = "/dev/ttyUSB1", "/dev/ttyUSB0"
    rig.buses["/dev/ttyUSB0"], rig.buses["/dev/ttyUSB1"] = rig.buses["/dev/ttyUSB1"], rig.buses["/dev/ttyUSB0"]
    assert client.post("/api/connect", json={}).status_code == 200
    assert client.post("/api/rotator/connect", json={}).status_code == 200
    assert routes.motor.port == "/dev/ttyUSB1" and routes.rotator_motor.port == "/dev/ttyUSB0"
    client.post("/api/move", json={"position": 123})
    assert "P=123" in rig.slide.log and "P=123" not in rig.rot.log


def test_single_motor_becomes_the_slider(client, rig):
    rig.ports.pop()
    r = client.post("/api/detect", json={}).json()
    assert r["message"] == "One motor found; it is now the slider."
    assert r["motors"][0]["assigned"] == "slider"
    assert client.post("/api/connect", json={}).status_code == 200


def test_daisy_chain_addresses(client, rig):
    rig.rot.addr = 2
    rig.buses["/dev/ttyUSB0"].motors[2] = rig.buses["/dev/ttyUSB1"].motors.pop(1)
    rig.ports.pop()
    found = client.post("/api/detect", json={}).json()["motors"]
    assert [(m["device"], m["address"]) for m in found] == [("/dev/ttyUSB0", 1), ("/dev/ttyUSB0", 2)]


def test_motor_without_address_listed_once(client, rig):
    rig.slide.any_address = True  # obeys every address byte
    rig.ports.pop()
    found = client.post("/api/detect", json={}).json()["motors"]
    assert len(found) == 1 and found[0]["any_address"]


def test_reset_gives_the_address_back(client, rig):
    """A reset clears the motor's address; alone on its adapter, it gets it back."""
    client.post("/api/assign", json={"axis": "slider", "device": "/dev/ttyUSB0", "address": 1})
    client.post("/api/connect", json={})
    rig.slide.pos = rig.slide.target = 777
    r = client.post("/api/reset", json={})
    assert r.status_code == 200 and r.json()["position"] == 777, r.json()
    assert rig.slide.addr == 1 and "SADDR1" in rig.slide.log
    assert client.post("/api/move", json={"position": 800}).status_code == 200 and "P=800" in rig.slide.log


def test_connect_gives_a_lone_motor_its_address(client, rig):
    rig.slide.addr = 0  # power-cycled: no address
    client.post("/api/assign", json={"axis": "slider", "device": "/dev/ttyUSB0", "address": 1})
    assert client.post("/api/connect", json={}).status_code == 200
    assert rig.slide.addr == 1


def test_detect_gives_a_lone_motor_its_address(client, rig):
    rig.slide.addr = rig.rot.addr = 0
    found = client.post("/api/detect", json={}).json()["motors"]
    assert [(m["device"], m["address"], m.get("readdressed")) for m in found] == [
        ("/dev/ttyUSB0", 1, True), ("/dev/ttyUSB1", 1, True)]


def test_no_address_given_on_a_shared_port(client, rig):
    """On a daisy chain a global SADDR would reach every motor, so it isn't sent."""
    rig.rot.addr = 2
    rig.buses["/dev/ttyUSB0"].motors[2] = rig.rot
    rig.slide.addr = 0
    client.post("/api/assign", json={"axis": "slider", "device": "/dev/ttyUSB0", "address": 1})
    r = client.post("/api/connect", json={})
    assert r.status_code == 502 and "no answer from address 1" in r.json()["detail"]
    assert not any(c.startswith("SADDR") for c in rig.slide.log + rig.rot.log)


def test_one_motor_cannot_be_both(client, rig):
    client.post("/api/assign", json={"axis": "slider", "device": "/dev/ttyUSB0", "address": 1})
    client.post("/api/assign", json={"axis": "rotator", "device": "/dev/ttyUSB0", "address": 1})
    assert set(routes.devices.load()) == {"rotator"}


def test_unplugged_adapter_is_reported(client, rig):
    client.post("/api/assign", json={"axis": "slider", "device": "/dev/ttyUSB0", "address": 1})
    rig.ports.pop(0)
    r = client.post("/api/connect", json={})
    assert r.status_code == 409 and "isn't plugged in" in r.json()["detail"]


def test_assign_refused_while_connected(client, rig):
    client.post("/api/assign", json={"axis": "slider", "device": "/dev/ttyUSB0", "address": 1})
    client.post("/api/connect", json={})
    r = client.post("/api/assign", json={"axis": "slider", "device": "/dev/ttyUSB1", "address": 1})
    assert r.status_code == 409


def test_find_adapter_by_socket_when_serial_numbers_match():
    ports = [port("/dev/ttyUSB0", "SAME", "1-1.2"), port("/dev/ttyUSB1", "SAME", "1-1.1")]
    saved = {"serial_number": "SAME", "vid": 0x0403, "pid": 0x6001, "location": "1-1.1", "device": "/dev/ttyUSB0"}
    assert find_adapter(saved, ports) == "/dev/ttyUSB1"


def test_reset_clears_fault_and_keeps_position(client, rig):
    client.post("/api/assign", json={"axis": "slider", "device": "/dev/ttyUSB0", "address": 1})
    client.post("/api/connect", json={})
    rig.slide.pos = rig.slide.target = 4321
    rig.slide.faulted = True
    assert client.get("/api/status").json()["slider"]["flags"]["Excessive Position Error"]
    r = client.post("/api/reset", json={}).json()
    assert r == {"position": 4321, "status_word": 0, "kept_position": True}
    assert rig.slide.log.index("Z") < rig.slide.log.index("O=4321")


def test_nudge_refuses_a_faulted_motor(client, rig):
    rig.slide.faulted = True
    r = client.post("/api/nudge", json={"device": "/dev/ttyUSB0", "address": 1})
    assert r.status_code == 409 and "Reset it first" in r.json()["detail"]
    assert "G" not in rig.slide.log


def test_unassigned_rotator_never_renames_the_slider(client, rig, monkeypatch):
    """The rotator used to fall back to the slider's port and give the slider's freshly powered
    motor address 2, after which the slider answered nowhere."""
    rig.slide.addr = rig.rot.addr = 0  # both just powered on
    client.post("/api/assign", json={"axis": "slider", "device": "/dev/ttyUSB0", "address": 1})
    monkeypatch.setattr(routes.rotator_motor, "port", "")
    r = client.post("/api/rotator/connect", json={})
    assert r.status_code == 409 and "Detect" in r.json()["detail"]
    assert not any(c.startswith("SADDR") for c in rig.slide.log)
    assert client.post("/api/connect", json={}).status_code == 200 and rig.slide.addr == 1


def test_new_motor_becomes_the_rotator(client, rig):
    rig.ports.pop()
    client.post("/api/detect", json={})  # one motor: the slider
    rig.ports.append(port("/dev/ttyUSB1", "B2", "1-1.2"))
    r = client.post("/api/detect", json={}).json()
    assert [(m["device"], m["assigned"]) for m in r["motors"]] == [("/dev/ttyUSB0", "slider"), ("/dev/ttyUSB1", "rotator")]
    assert client.post("/api/rotator/connect", json={}).status_code == 200
    client.post("/api/rotator/move", json={"position": 50})
    assert "P=50" in rig.rot.log and "P=50" not in rig.slide.log


def test_silent_adapter_is_listed(client, rig):
    rig.buses["/dev/ttyUSB1"].motors.clear()
    r = client.post("/api/detect", json={}).json()
    assert [p["device"] for p in r["silent"]] == ["/dev/ttyUSB1"]


# An RS-232 daisy chain: the Pi talks to the first motor, each motor passes on what it receives
# only with ECHO, and the last one talks back to the Pi. Its replies also go down the chain.

class ChainMotor(BusMotor):
    def __init__(self):
        super().__init__(addr=0)  # just powered on: no address, no echo
        self.echo = self.asleep = False
        self.selected = None

    def power_cycle(self):
        self.addr, self.echo, self.asleep, self.selected = 0, False, False, None
        self.pos = self.target = 0

    def receive(self, data: bytes) -> bytes:
        """Bytes in, bytes out to the next motor (or the Pi)."""
        out, line = b"", b""
        for b in data:
            if b >= 128:
                self.selected = b - 128
                out += bytes([b]) if self.echo else b""
            elif b == 13:
                out += (line + b"\r") if self.echo else b""  # echoed as it arrives, before it runs
                out += self._run(line.decode())
                line = b""
            else:
                line += bytes([b])
        return out

    def _run(self, cmd: str) -> bytes:
        if self.selected is None or not (self.selected == 0 or (self.addr and self.selected == self.addr)):
            return b""
        replies = b""
        for c in cmd.split():
            if self.asleep and c != "WAKE":
                continue
            if c == "SLEEP":
                self.asleep = True
            elif c == "WAKE":
                self.asleep = False
            elif c == "ECHO":
                self.echo = True
            elif c == "Z":
                self.echo = self.asleep = False
                self.selected = None
            self._execute(c)
            replies, self.buf = replies + self.buf, b""
        return replies


class ChainBus:
    def __init__(self, motors):
        self.motors, self.buf = motors, b""

    def write(self, data: bytes):
        for m in self.motors:
            data = m.receive(data)
        self.buf += data

    def read(self, n=1):
        time.sleep(0.005)
        out, self.buf = self.buf, b""
        return out

    @property
    def in_waiting(self):
        return len(self.buf)

    def reset_input_buffer(self):
        self.buf = b""

    def close(self):
        pass


@pytest.fixture
def chain(rig):
    first, second = ChainMotor(), ChainMotor()
    rig.buses["/dev/ttyUSB0"] = ChainBus([first, second])
    rig.ports.pop()
    return SimpleNamespace(first=first, second=second)


def test_fresh_chain_is_set_up_by_detect(client, chain):
    r = client.post("/api/detect", json={}).json()
    assert [(m["device"], m["address"], m["assigned"]) for m in r["motors"]] == [
        ("/dev/ttyUSB0", 1, "slider"), ("/dev/ttyUSB0", 2, "rotator")], r
    assert (chain.first.addr, chain.second.addr) == (1, 2) and chain.first.echo and chain.second.echo
    assert client.post("/api/connect", json={}).status_code == 200
    assert client.post("/api/rotator/connect", json={}).status_code == 200
    client.post("/api/move", json={"position": 300})
    client.post("/api/rotator/move", json={"position": 40})
    assert chain.first.target == 300 and chain.second.target == 40
    st = client.get("/api/status").json()
    assert "error" not in st["slider"] and "error" not in st["rotator"], st
    assert client.get("/api/info").json()["firmware_reply"] == "SIM/440C"  # the echoed RSP is removed


def test_chain_set_up_again_on_connect_after_power_cycle(client, chain):
    client.post("/api/detect", json={})
    for m in (chain.first, chain.second):
        m.power_cycle()
    assert client.post("/api/rotator/connect", json={}).status_code == 200
    assert client.post("/api/connect", json={}).status_code == 200
    assert (chain.first.addr, chain.second.addr) == (1, 2)  # same order every time


def test_chain_set_up_again_when_only_one_motor_lost_its_address(client, chain):
    client.post("/api/detect", json={})
    chain.second.power_cycle()  # the Pi now hears nothing, though the first motor still has address 1
    assert client.post("/api/connect", json={}).status_code == 200
    assert client.post("/api/rotator/connect", json={}).status_code == 200
    assert (chain.first.addr, chain.second.addr) == (1, 2)


@pytest.mark.parametrize("which", ["first", "second"])
def test_reset_in_a_chain_resets_only_that_motor(client, chain, which):
    client.post("/api/detect", json={})
    client.post("/api/connect", json={})
    client.post("/api/rotator/connect", json={})
    chain.first.pos = chain.first.target = 111
    chain.second.pos = chain.second.target = 222
    target, other = (chain.first, chain.second) if which == "first" else (chain.second, chain.first)
    target.faulted = True
    resets = (target.log.count("Z"), other.log.count("Z"))
    path = "/api/reset" if which == "first" else "/api/rotator/reset"
    r = client.post(path, json={})
    assert r.status_code == 200 and r.json()["kept_position"], r.json()
    assert not target.faulted and target.log.count("Z") == resets[0] + 1
    assert other.log.count("Z") == resets[1] and other.pos == (111 if which == "second" else 222)
    assert (chain.first.addr, chain.second.addr) == (1, 2)
    assert client.get("/api/status").json()["slider"]["position"] == 111
    assert client.get("/api/status").json()["rotator"]["position"] == 222


def test_nothing_on_the_adapter(client, rig):
    rig.buses["/dev/ttyUSB1"] = ChainBus([])
    r = client.post("/api/detect", json={}).json()
    assert [p["device"] for p in r["silent"]] == ["/dev/ttyUSB1"]
