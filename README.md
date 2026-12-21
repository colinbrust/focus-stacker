# focus-stacker
Focus stacking controller for Raspberry Pi and Smartmotor

Target motor: Animatics SM2315D-S2, Class 4 firmware 440C, RS-232, address 1.

## Run

Requires [uv](https://docs.astral.sh/uv/).

Without hardware (simulated motor):

    SM_PORT=sim uv run uvicorn focus_stacker.app:app --reload

Then open http://127.0.0.1:8000 and click **Connect**.

With a motor, reachable from other devices on the network:

    SM_PORT=/dev/ttyUSB0 uv run uvicorn focus_stacker.app:app --host 0.0.0.0 --port 8000

Then open `http://<pi-ip>:8000`. On a Mac the port looks like `/dev/tty.usbserial-XXXX`.
The API has no authentication, so only do this on a network you trust.

## TODO before running on the real motor

Obstruction protection has not been verified on hardware. The motor's firmware should cut
power when the shaft falls too far behind its commanded position (`E`, default 1000 counts).
This app never sets that limit, so it relies on whatever the motor has.

- [ ] With the current control software connected, send `RE` (position error limit) and
      `RAMPS` (power limit) and note the values.
- [ ] Power-cycle the motor, connect with this app, and send both again in the Terminal tab.
      The values should match.
- [ ] Do a slow, low-force test against something soft, with a hand on the power switch.
      "Excessive Position Error" and "Motor (Drive) Off" should light and the motor should go
      limp. At 5 RPM the default limit takes about 6 seconds to trip.
- [ ] Set `E=` and `AMPS=` to the noted values every time the app connects.
- [ ] Block moves after a fault until **Clear Flags** is pressed. On firmware 4.40, the next
      Go or jog clears the fault and pushes again.

Reference: [vendor addendum for firmware 4.40](https://www2.keck.hawaii.edu/realpublic/inst/nirc2/technical/animatics_manual.pdf), section 1.6.

## Configuration

| Variable  | Default        | Meaning                                |
|-----------|----------------|----------------------------------------|
| `SM_PORT` | `/dev/ttyUSB0` | Serial port, or `sim` for no hardware  |
| `SM_BAUD` | `9600`         | Baud rate                              |
| `SM_ADDR` | `1`            | Motor address                          |

## Layout

| Path (in `src/focus_stacker/`) | Contents                                        |
|--------------------------------|-------------------------------------------------|
| `app.py`                       | FastAPI app, error handling, serves the frontend |
| `routes.py`                    | `/api` endpoints                                |
| `schemas.py`                   | Request bodies                                  |
| `motor.py`                     | Serial connection                               |
| `simulator.py`                 | Fake motor                                      |
| `protocol.py`                  | Unit conversions and status bits                |
| `config.py`                    | Environment variables                           |
| `static/index.html`            | Frontend                                        |
