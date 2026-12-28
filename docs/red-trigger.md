# Wiring the RED record trigger

The app starts and stops RED recording by switching one Raspberry Pi GPIO pin. In Continuous
mode it starts recording when the slider reaches full speed and stops it before the slider
slows down, once per pass. This page explains how to connect that pin to the camera.

**Short answer:** yes, use an optocoupler (or a relay). The camera starts or stops recording when
its trigger pin is connected to its ground. An optocoupler makes that connection when the Pi
tells it to, without any wire running between the Pi and the camera.

## 1. The camera's trigger pin

RED's current cameras (KOMODO, KOMODO-X, V-RAPTOR) have a 9-pin EXT (extension) port.
According to RED's operation guides:

| Pin | Name | What it does |
|-----|------|--------------|
| 3 | GPO | Output, 3.3 V logic. Can be set to *Recording Indicator Out* (optional, see section 5) |
| 6 | GPI | Input, 3.3 V logic, held high by a resistor inside the camera. **Connect it to pin 9 to start or stop recording** |
| 9 | GND | Signal and power ground |

The other pins (5 V out, timecode, genlock, RS-232) aren't used. Don't connect anything to them.

**Your 9-pin breakout cable** plugs into this port. For example, RED sells one as
790-0685 "9-Pin EXT to Flying Lead". You only need two of its wires: the one for pin 6 (GPI)
and the one for pin 9 (GND). Tape off the rest so their bare ends can't touch anything; pin 1
carries 5 V whenever 5 V AUX is turned on in the camera's Power menu. RED's port pages don't
list wire colors, so find the two wires before wiring:

1. Read the cable's label or data sheet. It may list the color for each pin.
2. If it doesn't, set a multimeter to continuity (beep) mode. Touch one probe to a pin of the
   plug and the other to each wire in turn, until you find the wire for pin 6 and the wire for
   pin 9. The pin numbers are on the plug's face, or in the port drawing in the camera's guide.
3. If your camera isn't one of the three above, look up its EXT port in its operation guide on
   docs.red.com, and check that it also has GPI on pin 6 and GND on pin 9.

**Test the camera before adding any electronics.** With the camera on and the cable plugged in,
briefly touch the GPI wire to the ground wire. Recording should start. Touch them again and it
should stop. If nothing happens, set the camera's GPI function to record start/stop: look for
GPI in the camera's settings menu. The menu location differs by model and firmware, so this
guide doesn't give it. On V-RAPTOR the pin is labeled "R/S" (record start/stop). Get this
working before going on.

## 2. Why an optocoupler

You could wire the Pi's pin straight to the camera, since both use 3.3 V logic. But the Pi and
the camera have separate power supplies, and a direct wire also connects their grounds. Two
supplies joined that way can carry current through the signal ground (a ground loop). That
can cause glitches, and in the worst case damage a pin on the Pi or, much worse, on the camera.

An optocoupler is a small LED and a light-sensitive transistor sealed in one 4- or 6-pin chip.
The Pi lights the LED, and the transistor then connects the camera's GPI to the camera's ground.
That is exactly the switch closure the camera's input is designed for. No wire runs between the
two sides.

A relay module works too (it is what the Sony uses). It is bigger and clicks. Its contacts go in
place of the optocoupler's transistor: COM to camera GND (pin 9), NO (normally open) to camera
GPI (pin 6).

## 3. Parts

- **Optocoupler**: PC817, or a 4N25 / 4N35. All are cheap and common. Phototransistor-output
  types are fine: the camera's input only needs a tiny current.
- **Resistor**: 330 Ω (220–470 Ω is fine), for the LED. About 6 mA from the Pi's 3.3 V.
- A small piece of protoboard, or a breadboard while testing. Some heat-shrink.

## 4. Wiring

The defaults use GPIO 23 (BCM numbering), which is **physical pin 16** on the Pi's 40-pin header.

```text
 Raspberry Pi                    PC817                        RED EXT cable
                             ┌───────────┐
 GPIO 23 (pin 16) ──[330 Ω]──┤1 anode   4├── collector ──── GPI  (pin 6)
 GND     (pin 14) ───────────┤2 cathode 3├── emitter   ──── GND  (pin 9)
                             └───────────┘
```

| From | To |
|------|----|
| Pi physical pin 16 (GPIO 23) | 330 Ω resistor, then optocoupler pin 1 (anode) |
| Pi physical pin 14 (GND) | optocoupler pin 2 (cathode) |
| Optocoupler pin 4 (collector) | camera GPI wire (EXT pin 6) |
| Optocoupler pin 3 (emitter) | camera GND wire (EXT pin 9) |

For a 4N25 or 4N35 (6 pins): anode is 1, cathode 2, emitter 4, collector 5. Leave 3 and 6
unconnected.

The PC817's pin 1 is marked with a dot. The camera's pins 6 and 9 connect only to the
optocoupler, never to the Pi.

**Polarity on the camera side matters.** The collector goes to GPI and the emitter to ground.
If the trigger does nothing, swap those two wires first.

### Software settings

The defaults already match this wiring, so nothing needs setting:

| Setting | Default | Meaning |
|---------|---------|---------|
| `FS_RED_GPIO` | `23` | Pi pin that drives the optocoupler |
| `FS_RED_ACTIVE_HIGH` | `1` | The pin goes high to light the LED |
| `FS_RED_TRIGGER` | `toggle` | Each closure starts or stops recording |
| `FS_RED_PULSE_S` | `0.2` | How long each closure lasts, in seconds |

To change one, add a line such as `FS_RED_GPIO=24` to `focus-stacker.env` in the project
folder, then restart the service with `sudo systemctl restart focus-stacker`. `hold` mode (closed
for as long as the camera should record) is only for a camera set to record while the input is
held. The RED start/stop input works on each closure, so keep `toggle`.

The service must run with `FS_HARDWARE=gpio`, which the install script sets. With `dummy` the
pin changes are only logged.

### Testing

1. Open the app and go to **Shot Setup → Continuous**.
2. Click **Test record start**. The camera should start recording. Click **Test record stop**.
3. Then run a short Continuous shot with one pass, and check the clip starts and ends where
   expected.

## 5. Optional: let the app see that the camera is recording

In toggle mode the app can't see whether a closure worked. It only knows what it asked for. If
one closure is missed (the camera was busy, a loose wire), the camera and the app disagree.
Every pass after that then records while the slider is going back instead of on the pass.

The camera's GPO pin can report recording (set its function to *Recording Indicator*, in the
same settings area as GPI). Connected back to the Pi, it lets the app check every start and
stop:

- If the camera doesn't respond within 1.5 s, the app stops the job with an error, instead of
  carrying on out of step.
- A Continuous shot isn't started if the camera is already recording.
- Shot Setup shows what the camera's indicator says.

Use a second optocoupler, the other way round:

```text
 RED EXT cable                   PC817                        Raspberry Pi
                             ┌───────────┐
 GPO (pin 3) ───[1 kΩ]───────┤1 anode   4├── collector ──── GPIO 24 (pin 18)
 GND (pin 9) ────────────────┤2 cathode 3├── emitter   ──── GND     (pin 20)
                             └───────────┘
```

Then add to `focus-stacker.env`:

```text
FS_RED_TALLY_GPIO=24
FS_RED_TALLY_ACTIVE_HIGH=0
```

`ACTIVE_HIGH=0` because the transistor pulls the Pi's pin low while the camera records. The app
holds the pin high when nothing pulls it down.

RED doesn't publish how much current the GPO can supply. The 1 kΩ resistor keeps it to about
2 mA, which a PC817 needs to switch reliably. If the indicator never shows "on" while recording,
connect the GPO more directly: camera GPO through a 1 kΩ resistor to Pi GPIO 24, and camera GND
to a Pi GND. Set `FS_RED_TALLY_ACTIVE_HIGH=1`. This joins the two grounds, which section 2
advises against, so only do it if the optocoupler version doesn't work.

## 6. Troubleshooting

| Problem | Check |
|---------|-------|
| Touching GPI to GND by hand does nothing | The camera's GPI function setting; the right two wires (continuity test) |
| By hand works, from the app doesn't | `FS_HARDWARE=gpio`; the Pi wire is on physical pin 16; collector and emitter not swapped; the LED resistor isn't too large |
| Records on the wrong passes | A missed closure. Stop and restart recording on the camera, then add the record indicator (section 5) |
| "The RED didn't start recording" error | The record indicator saw no change. Check the trigger, or that GPO is set to Recording Indicator |
| Recording starts late | The camera needs time to start. Increase **Record before Start** in Continuous mode |

## Sources

- RED KOMODO Operation Guide, Extension Port:
  <https://docs.red.com/955-0190_v1.3/955-0190_v1.3_REV-1.1_1_RED_PS_KOMODO_Operation_Guide/Content/B_MechDrawings/Extension_Port.htm>
- RED KOMODO-X Operation Guide, Extension Port:
  <https://docs.red.com/955-0219/955-0219_V1.0%20Rev-A%20RED%20PS,%20KOMODO-X%20Operation%20Guide/Content/B_MechDrawings/X_Extension_Port.htm>
- RED V-RAPTOR 8K S35 Operation Guide, Extension Port:
  <https://docs.red.com/955-0215/955-0215_V1.4_Rev-B%20RED%20PS,%20V-RAPTOR%208K%20S35%20Operation%20Guide/Content/A_MechDrawings/VR_Ports/VR_Extension_Port.htm>
