# focus-stacker
Focus stacking controller for Raspberry Pi and Smartmotor

Target motor: Animatics SM2315D-S2, Class 4 firmware 440C, RS-232, address 1.

## Run

Requires [uv](https://docs.astral.sh/uv/).

Without hardware (simulated motor):

    SM_PORT=sim uv run uvicorn focus_stacker.app:app --reload

Then open http://127.0.0.1:8000 and click **Connect** for each motor.

With motors, reachable from other devices on the network:

    FS_HARDWARE=gpio uv run uvicorn focus_stacker.app:app --host 0.0.0.0 --port 8000

Then open `http://<pi-ip>:8000`. On a Mac the port looks like `/dev/tty.usbserial-XXXX`.
`FS_HARDWARE=gpio` drives the camera pins; without it they are only logged.

### On the Pi, as a background service

    ./deploy/install-service.sh

This installs the dependencies and sets up a systemd service that starts on boot and restarts if
it crashes. Then open `http://<pi-hostname>.local:8000`. Run the script again after each
`git pull` to install any new dependencies and restart.

| Task | Command |
| --- | --- |
| Status | `systemctl status focus-stacker` |
| Live logs | `journalctl -u focus-stacker -f` |
| Restart | `sudo systemctl restart focus-stacker` |
| Stop until next boot | `sudo systemctl stop focus-stacker` |
| Remove | `./deploy/install-service.sh --uninstall` |

- `--dummy` runs it with the camera pins only logged. `--port 8001` uses another port. If
  photo-synthesizer's service is on the same Pi, it already has 8000, so this one uses 8001.
  The port is kept on later reinstalls.
- Your user needs to be in the `dialout` group (USB serial) and the `gpio` group (camera pins).
  The script warns if not. Fix with `sudo usermod -aG dialout,gpio $USER`, then reboot.
- Other settings go in `focus-stacker.env` in the project folder, one `NAME=value` per line
  (see Configuration). It isn't in git. Restart the service after editing it.
- Stopping the service ends any running job, stops the motors and stops a RED recording.
- The log (`journalctl -u focus-stacker`) lists every command sent to the motors and every fault
  with the position it happened at, for working out what led up to a trip.
- The service doesn't connect to the motors at boot. Open the page and click **Connect**.

### Finding the motors

Click **Detect** in the header. It asks every USB serial adapter for motors at addresses 1 to 4
and lists what answers, plus any adapter where nothing did. If there is only one motor, it becomes
the slider. If the slider is already assigned and one more motor turns up, it becomes the rotator.
Otherwise pick which is which (**Nudge** turns a motor a little and back so you can tell), then
**Connect** each one. The rotator won't connect until it is assigned (or `SM_ROTATOR_PORT` is set).

The choice is saved in `devices.json` with each adapter's USB serial number and the USB socket it
is in, so it is found again after a reboot even if `/dev/ttyUSB0` and `/dev/ttyUSB1` swap. If two
adapters report the same serial number (some cheap ones do), keep each in the same USB socket.
Once a motor is assigned, `SM_PORT` / `SM_ROTATOR_PORT` are ignored for it.

### Daisy chain (two motors on one adapter)

On an RS-232 chain the Pi talks to the first motor, each motor passes on what it receives once it
has `ECHO` turned on, and the last motor talks back to the Pi. After a power-up no motor has an
address or ECHO, so the Pi hears nothing at all until the chain is set up. Detect and Connect do
that when nothing on the adapter answers: `Z` to every motor, `ECHO` to every motor once per
motor (each turns on the next one's), `Z` again so every motor is in its power-up state, then for
each address in turn `SLEEP` to the motors that have one, `SADDR` to all (only the first motor
without an address is awake and listening), `ECHO` to the new address and `WAKE` to all. The motor
nearest the Pi becomes address 1, the next one 2, the same after every power-up, so the slider and
rotator assignments stay right. Setting the chain up resets every motor on it, so run Find Limits
again afterwards (a power cycle restarts the numbering anyway). If a Connect fails right after
switching the motors on, they may still be starting up: click it again.

**Reset Motor** on a chain resets only that motor and gives it its address and ECHO back while
the other motors sleep, so the other motor keeps its position.

### Reset Motor

After a fault (red light), **Reset Motor** in the sidebar resets that motor as if it had been
switched off and on (`Z`). The light goes back to green, the motor doesn't move, and the app
restores the position numbering, so the limits still apply. A reset (or power cycle) also
clears the motor's address, so it no longer answers at address 1. The app gives it its address back by itself after a reset, on Connect and in Detect: with
`SADDR` sent to all motors if it is the only motor on its adapter, or as described under Daisy
chain. A real power cycle restarts the
numbering at 0 wherever the motor is, so run Find Limits again after one. A reset also puts the
motor's own settings back to their power-on values. **Clear Flags** (`ZS`) doesn't clear a
position-error fault, and a plain `G` does but pushes again toward the old target.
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
- [ ] Block manual moves after a fault until the user acknowledges it. On firmware 4.40, the
      next Go, jog or program start clears the fault and pushes again. The app has to remember
      the fault itself: **Clear Flags** (`ZS`) does not reset a position error, only `G` does.
- [ ] Run a short program and check that it ends with an error, and does not move again, when
      the motor is blocked. So far this is only tested against a fake motor.

Reference: [vendor addendum for firmware 4.40](https://www2.keck.hawaii.edu/realpublic/inst/nirc2/technical/animatics_manual.pdf), section 1.6.

## GUI

- **Motor Setup**: **Slider** (speeds, limits, jogging, moves, **Find Limits**) and **Rotator**
  (speeds, counts per turn, jogging, going to an angle, stepping).
- **Shot Setup**: **Shoot-Move-Shoot** (Sony photos) and **Continuous** (RED recording). See below.
- **More**: Velocity mode, Terminal (raw commands) and Motor Info, for either motor.

The header connects each motor separately. **S** and **OFF** act on every connected motor, and so does
every Stop button. While a job runs (Find Limits, a shot or a program), commands to both motors are
refused. A bar under the header shows its progress.

## Find Limits

Finds the hard stops at each end of the rail. It drives toward the motor end at **Velocity**
in velocity mode, ignoring the software limits, and treats any of these as reaching the stop:

- **stopped moving**: in the last 0.1 s it covered less than a quarter of the planned distance;
- **slowed down**: in the last 0.3 s it covered less than 80% of the planned distance;
- **fell behind**: since starting, it is more than 200 counts + 0.1 s of travel + 1% of the
  distance behind plan.

The encoder is on the motor shaft, so if the coupling, belt, screw or a bumper gives, the shaft
keeps turning slowly after the carriage has stopped. Only the last two checks see that. Then it turns
the motor off (`OFF`) so it stops pushing. Resting on that stop, it renumbers the position (`O=-200`)
so the motor end limit, 200 counts inside the stop, is **0**. Then it does the same toward the far
end, sets the far end limit 200 counts inside that stop (a positive number: the rail length less
400), and moves to it. Positions saved before Find Limits (shot forms, programs) use the old numbering.

- Velocity must be at most 60 RPM. Velocity and acceleration together must cover at least
  10 counts in the first 0.1 s, which means at least about 3 RPM and 1 rev/s².
- Stop, S, OFF or Disconnect cancels it. Stopped before reaching the motor end, nothing changes;
  after it, the numbering has changed and the motor end limit is 0, but the far end limit hasn't.
- The message at the end says which check found each stop. An error says where it was and how
  it was moving just before.
- It ends with an error and does not move again if the motor faults, or if position reads
  take longer than 0.25 s, because then it could not see a stall in time.
- The simulator has hard stops at −4000 and 6000.

Not tested on hardware yet. Check how long the motor keeps pushing after it reaches each
stop, and that the first read after `G` no longer shows "Motor (Drive) Off".

## Programs

Programs save and run repeated moves. They have no tab in the GUI at the moment; use the
API (`/api/programs`). Every `interval_s` seconds a run goes to
`start`, then to `stop`. If a run takes longer than the interval, the next one follows
immediately. No new run begins after `duration_s`, but a run in progress is completed.

Programs are saved in `programs.json` in the folder the server is started from. It can be
edited by hand:

    {
      "Slow pass": {
        "start": 0,
        "stop": 1000,
        "velocity": 50.0,
        "accel": 10.0,
        "interval_s": 60.0,
        "duration_s": 600.0
      }
    }

Positions are in encoder counts (2000 per revolution), velocity in RPM, acceleration in rev/s².

- Stop, S, OFF or Disconnect ends the program. Other motor commands are refused while it runs.
- A motor fault, a missed position or a lost connection ends it with an error. It never retries.
- It runs on the server, so closing the browser does not stop it. Restarting the server does,
  and it does not resume.

## Shot Setup

Both modes repeat a slider pass at each rotator position. Under **Rotator**, give a **Start position**
and an **End position** in degrees and a **Number of steps** between them (or the degrees per step).
A pass is shot at the start position and after each step: 17° to 126° clockwise in 4 steps shoots at
17°, 44.25°, 71.5°, 98.75° and 126°. **0 steps** means the rotator isn't used and needn't be connected.
Positions are from the rotator's zero, as the page shows them (after Reverse direction), and 0 to 360
is one full turn. It first turns to the start position the short way, on whichever turn it is nearest
to; **Turn back to the start position** returns there at the end. Each position is rounded from the
first, so rounding errors don't add up.

**Position the slider and subject**, at the top of Shot Setup, has hold-to-jog arrows (slow or fast:
Motor Setup's Velocity and Fast velocity), steps of a chosen size (slider units, or degrees), and Go to
Start / Stop for the mode shown. Use **Here** beside a Start or Stop to copy the position. A jog always
stops when the button is let go, the pointer is lost, or the window loses focus.
**Each pass: alternates direction** runs every other pass from Stop to Start, so the slider doesn't
return between passes. Moves that aren't filmed or photographed (to the first photo, back to
Start, to the run-up) use **Return speed** (default 30 RPM; empty = the shot's own speed), with the
shot's acceleration.

Slider distances can be entered in counts, motor revolutions or mm. mm only works once **Travel per rev**
is set under Motor Setup → Slider. **Here** copies the slider's current position, and ⏮/⏭ copy a limit.
The summary under each form updates as you type and shows the photo count, time and any problem. The
forms are remembered in the browser.

### Shoot-move-shoot

At each position: move, wait **Settle**, half-press, shutter, release, wait **Wait after photo**. The
positions are either every **Step** from Start (plus Stop if the last step falls short and the box is
ticked) or **Photos per pass** spread evenly from Start to Stop. The Sony is fired the same way as in
photo-synthesizer: the focus relay closes for **Half-press**, then the shutter relay for **Shutter held**,
then both open again, even if something failed. **Test shot** takes one photo.

### Continuous

The RED should record only while the slider moves at constant speed. So each pass starts far enough
before Start, and ends far enough after Stop, for the slider to reach full speed and stop again:
`speed² / (2 × acceleration)`, plus **Record before / after**, plus 0.1 s at full speed. Recording starts
when the slider passes Start minus the pre-roll and stops when it passes Stop plus the post-roll. That
is checked about every 50 ms, so the trigger can be up to one reading late. The summary shows the whole
run, which must fit inside the slider limits. The speed can be given in RPM or as how long Start to Stop
should take. If the job ends for any reason (Stop, a fault, an error), recording is stopped.

### Not tested on hardware yet

- **Rotator**: everything. It can share the slider's adapter through a daisy-chain cable, or have
  its own adapter; Detect finds it either way. Set **Counts per turn** to 2000 × the gear ratio.
- **Daisy chain setup**: follows the ECHO / SLEEP / WAKE routine in the Animatics manual (see Daisy chain),
  but it has only been run against a simulated chain.
- **Sony**: the relay pins are photo-synthesizer's camera_1 (focus GPIO 14, active low; shutter GPIO 15,
  active high). GPIO 14 and 15 are also the Pi's UART pins, which is fine while the motors use a USB
  serial adapter. photo-synthesizer and this app can't both drive the same pins on one Pi.
- **RED**: started and stopped by one GPIO line (GPIO 23) through an optocoupler into the camera's
  GPI. Each 0.2 s closure starts or stops recording. See [docs/red-trigger.md](docs/red-trigger.md)
  for the wiring and camera settings. Optionally, the camera's record indicator (GPO) can be read
  back on another pin (`FS_RED_TALLY_GPIO`), so each start and stop is checked. Without it, a
  missed closure leaves the camera out of step: check the camera's tally on the first passes.
  Use **Test record start/stop** first. Network control (RED's RCP2) isn't built.
- Pins are simulated (only logged) unless `FS_HARDWARE=gpio`.

## Configuration

| Variable  | Default        | Meaning                                |
|-----------|----------------|----------------------------------------|
| `SM_PORT` | `/dev/ttyUSB0` | Slider serial port if Detect hasn't assigned one, or `sim` for no hardware |
| `SM_BAUD` | `9600`         | Baud rate                              |
| `SM_ADDR` | `1`            | Slider motor address                   |
| `SM_ROTATOR_PORT` | none (use Detect) | Rotator serial port, to skip Detect; `SM_PORT`'s value for a daisy chain |
| `SM_ROTATOR_BAUD` | same as `SM_BAUD` | |
| `SM_ROTATOR_ADDR` | `2`     | Rotator motor address                  |
| `SM_PROGRAMS` | `programs.json` | Where programs are saved          |
| `SM_DEVICES` | `devices.json` | Which adapter is which motor, set by Detect |
| `FS_HARDWARE` | `dummy`    | `gpio` to drive the camera pins (on the Pi) |
| `FS_SONY_FOCUS_GPIO` | `14` | Sony half-press relay (BCM number)    |
| `FS_SONY_FOCUS_ACTIVE_HIGH` | `0` | `1` if that relay switches on when the pin is high |
| `FS_SONY_SHUTTER_GPIO` | `15` | Sony shutter relay                  |
| `FS_SONY_SHUTTER_ACTIVE_HIGH` | `1` |                                 |
| `FS_RED_GPIO` | `23`       | RED record trigger                     |
| `FS_RED_ACTIVE_HIGH` | `1` |                                        |
| `FS_RED_TRIGGER` | `toggle` | `toggle` (pulse starts/stops) or `hold` (on while recording) |
| `FS_RED_PULSE_S` | `0.2`   | Pulse length in toggle mode            |
| `FS_RED_TALLY_GPIO` | none   | Pin reading the camera's Recording Indicator (GPO); unset = not checked |
| `FS_RED_TALLY_ACTIVE_HIGH` | `1` | `0` when read through an optocoupler |
| `FS_RED_TALLY_WAIT_S` | `1.5` | How long the camera gets to start or stop |

With `SM_PORT=sim` both motors are simulated: the slider has hard stops at −4000 and 6000, and the
rotator turns freely.
