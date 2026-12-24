# Marquee physical remote

A 52 × 156 × 22.5 mm remote: a 2.41" AMOLED touchscreen (Waveshare ESP32-S3-Touch-AMOLED-2.41 **V2**),
14 clicky mouse-switch buttons with amber backlight, an IR LED, vibration, wake on pickup and USB-C charging.

> **Status: designed, not yet built.** The PCB passes DRC and the shell passes an interference
> check against the board, the module and the switches, but nothing has been printed or
> assembled yet. Read "Check before you order" first.

![assembled](order/pictures/shell_assembled.png)

## What's in here

| Path | What it is |
|---|---|
| `order/` | **Everything you upload to JLC**, plus pictures and the fit-check report |
| `layout.py` | Single source of truth: module, button positions, switch rotations, screw positions, Z stack |
| `pcb/build_board.py` | Places every part and assigns nets (KiCad 7 Python) |
| `pcb/route.py`, `pcb/repair.py` | Autoroute with Freerouting, close any gaps, pour ground, DRC |
| `pcb/export_fab.py` | Gerbers, drill, JLC BOM and CPL |
| `pcb/marquee_remote.kicad_pcb` | The routed board; opens in KiCad 7 or newer |
| `cad/shell.py` | Front shell, back shell and 14 caps (STEP + STL) with an interference check |
| `cad/dock.py`, `cad/render_dock.py` | Charging dock (body, bottom plate, plug sled) with its own fit check against the shell |
| `cad/concept.py` | The earlier look-and-feel concept (superseded by `shell.py`) |
| `build_all.sh` | Rebuilds everything from `layout.py` |

## How it fits together

![section](order/pictures/shell_section.png)

From the front: front shell (grey) → caps → the AMOLED module (its glass sits under a 0.8 mm lip) →
the module's own 3.5 mm brass standoffs → **our button PCB** → battery → rubberised back.

* The button PCB is screwed to the module's standoffs (4 × M2), so screen and buttons are one unit.
* Five M2 × 16 screws go from the back, through the PCB, into bosses on the front shell. That clamps
  the whole stack; there are no clips.
* Caps sit on the switch plungers. A flange under the front plate keeps them in. Travel to the click is
  about 0.55 mm, like a mouse button.

![exploded](order/pictures/shell_exploded.png)

## Electronics

| Function | Parts | ESP32-S3 pin (module header) |
|---|---|---|
| 14 buttons | Omron D2FC-F-7N(20M) → TCA9555 I/O expander at I²C **0x27** (internal pull-ups) | SDA/SCL shared with the module; INT → **IO1** (also wakes from deep sleep) |
| Backlight | 14 amber 0603 LEDs, 680 Ω each from 3V3, one AO3400A low-side switch | **IO8** (PWM dims it) |
| IR blaster | 3 mm 940 nm LED + 22 Ω from the battery, AO3400A | **IO7** (RMT peripheral) |
| Vibration | 10 mm coin motor on two pads on the back, AO3400A + flyback diode | **IO38** |
| USB-C | HRO TYPE-C-31-M-12, 5.1 kΩ CC pull-downs, USBLC6-2SC6 ESD | VBUS / D+ / D− to the module's USB pins, so charging (the module's ETA6098) and flashing both work through the remote's port |
| Battery | MX1.25 / PicoBlade 2-pin on the back: **pin 1 = +**, pin 2 = − | module BAT pin |
| Wake on pickup | the module's onboard IMU | IO18 interrupt (via the module's expander) |

TCA9555 port map: P00 Up, P01 Down, P02 Left, P03 Right, P04 OK, P05 Back, P06 Home, P07 Play/Pause,
P10 Vol+, P11 Vol−, P12 Mute, P13 Power, P14 Custom 1, P15 Custom 2. P16 and P17 are spare test pads.
Switch references: SW1 Back, SW2 Home, SW3 Play, SW4 Up, SW5 Down, SW6 Left, SW7 Right, SW8 OK,
SW9 Vol−, SW10 Mute, SW11 Vol+, SW12 Power, SW13 Custom 1, SW14 Custom 2.

Board: 2 layers, 1.6 mm, 47.1 × 149.4 mm, ground poured on both sides. Nothing is placed under the
module except the header holes and its four mounting holes (there's only 3.5 mm of room).

## Ordering

### 1. PCB and assembly (JLCPCB)
Upload `order/pcb/marquee_remote_gerbers.zip`, then for assembly `bom_jlc.csv` and `cpl_jlc.csv`.
The two parts you solder yourself (D15 IR LED, J3 battery connector) are in `hand_solder.csv`
instead, because JLC rejects BOM lines that have no placement.

* 2 layers, 1.6 mm, any colour (black looks right behind the translucent caps).
* Assembly: top side. The 14 switches are through-hole: choose the option that includes
  through-hole assembly, or remove them from the BOM and solder them yourself (3 pins each, easy).
* **In the placement preview, check the rotation and pin-1 of U1 (TCA9555), Q1–Q3, U2, the LEDs and
  J2.** JLC's machine angles differ from KiCad's for some packages; `export_fab.py` already corrects
  SOT-23 and TSSOP, but confirm it on screen.

### 2. Printed parts (JLC 3D printing)
* `order/print/front.step`: matte grey. MJF PA12 in its natural grey is a good match.
* `order/print/back.step`: MJF PA12 dyed black, then a soft-touch or rubberised coating
  (for example a rubber spray paint) for the grip.
* `order/print/caps/*.step` (14 files): for **backlit icons**, print in a translucent resin, paint
  them black, then lightly sand the raised icons (0.25 mm tall) so the light shows through. For plain
  glossy black caps with no backlit icons, print in black resin and skip the paint.

### 3. Buy separately
* Waveshare ESP32-S3-Touch-AMOLED-2.41 **V2**.
* LiPo, **603450** size (6 × 34 × 50 mm, about 1200 mAh) with a protection circuit (PCM) and a
  1.25 mm 2-pin plug. The pocket takes up to 35 × 53.5 mm.
  **Check its polarity against pin 1 = +** before plugging in; these plugs are not standardised.
* 10 mm coin vibration motor (1027 type, 3 V).
* 3 mm 940 nm IR LED (any; Everlight IR204C-A is a common one).
* Molex PicoBlade 53047-0210 (2-pin through-hole header).
* Screws: 4 × M2 × 4 pan head (PCB to module standoffs) and 5 × M2 × 16 pan head **thread-forming
  for plastic** (shell; heads must fit a 4.2 mm hole, so no "pan washer" heads).
* A 2 × 17, 2.54 mm pin header (see "Check before you order").

## Assembly

1. Solder on the back of the PCB: the battery connector J3 (body on the back, solder from the
   front) and the motor wires to the two square back pads (TP1 +, TP2 −).
2. Solder the IR LED (D15) lying flat, its lens poking past the top edge of the board.
3. Join the module and the PCB with the 2 × 17 header, then screw the PCB to the module's
   standoffs with the four M2 × 4 screws. Trim the header pins on the back to about 1 mm.
4. Trim the switch leads on the back of the PCB, above the battery, to about 1 mm and cover them with
   Kapton tape or a thin plastic sheet, so nothing sharp can press on the battery.
5. Stick the motor into the ring on the back shell and the battery into its pocket (double-sided foam).
6. Drop the caps into the front shell (face down), lay the module + PCB in, plug in the battery,
   close the back and fit the five M2 × 16 screws.

## Charging dock

![docked](order/pictures/dock_docked.png)

The remote drops into a cradle that leans it back 15°, onto a USB-C plug that comes up through
the cradle floor into the remote's own charging port. It needs no change to the remote's PCB or shell.
The base is 72 × 82 mm and about 54 mm tall, with a USB-C socket on the back for any phone charger.

| | |
|---|---|
| ![empty](order/pictures/dock_empty.png) | ![section](order/pictures/dock_section.png) |

**How it works.** Two ready-made Adafruit boards do the electrical part, joined by two wires:

* **Plug: Adafruit 5978** (USB Type C Plug Breakout). It screws to the printed sled, and its top
  edge butts against the underside of the cradle floor. The plug stands 8.75 mm above the floor,
  so it goes 6.35 mm into the remote's port (6.65 mm is fully home). The remote's weight and your
  push land on the cradle floor, not on the plug or the remote's port.
* **Power in: Adafruit 4090** (USB C Breakout, Downstream). Its 5.1 kΩ resistors on both CC pins
  make a USB-C charger switch on 5 V. It screws in behind the back wall.

The cradle has 0.45 mm of clearance all round and lines the port up with the plug. The front wall
stays below the bottom row of buttons, so docking never presses one.

### Order
* `order/print/dock/dock_body.step`, `dock_plate.step`, `dock_sled.step`: MJF PA12 dyed black is
  a good match for the back shell. Add them to the same JLC order as the shell to share shipping.
  They also print at home in PETG; the body needs supports under the top of the base.
* Adafruit **5978** and **4090** (about $3 each from Adafruit, Digi-Key, Mouser, The Pi Hut).
* About 15 cm of 26 AWG silicone wire.
* Screws, all thread-forming for plastic: 4 × M2 × 6 pan head for the boards, 4 × M3 × 8 pan head
  for the bottom plate.
* Weight: 150–200 g of stick-on steel wheel-balancing weights (any car parts store). The printed
  dock alone is only about 60 g.
* A washable sticky gel pad or two Command strips for the bottom (see the note below).

### Assemble
1. **Wires.** Solder a 7 cm wire to **VBUS** and one to **GND** on the plug board, from the side
   with the pin labels (they're the two outer pins of the 5-pin row). Solder the other ends to
   **VBUS** and **GND** on the socket board, from the side without the receptacle.
2. **Plug board to sled.** Lay the plug board on the sled's flat face, pin labels facing up (the
   side with the Adafruit name goes down), and the plug at the sled end that has the shallow pocket. Fix it with two M2 × 6 through the board's two mounting holes.
3. **Socket board.** Turn the body upside down. Slide the socket board in, receptacle first and
   facing down, until its edge sits in the slot in the back wall and the receptacle shows through
   the window. Fix it with two M2 × 6 into the bosses.
4. **Sled.** Push the sled up the slanted channel, plug first, until the plug pokes through the
   cradle floor and the board stops against the floor. Run the wires down the gap on the plug board's
   labelled side.
5. **Test before closing.** Plug in a charger and check for 5 V between the plug's shell (GND) and
   VBUS. A USB-C power meter between the charger and the dock works too. Then dock the remote and check
   that it draws current.
6. **Weights.** Stick the weights to the top of the bottom plate, along both sides and across the
   front. Keep them under 6 mm tall and clear of the post in the middle and the back 16 mm, where
   the socket board sits.
7. **Close.** Fit the plate so its post goes under the sled. The post holds the sled up against the
   floor when you push the remote in. Screw it down with four M3 × 8.

**Hold the dock when you lift the remote out, at least at first.** A USB-C plug takes roughly
8–20 N to pull out (it loosens with use), and even a weighted dock weighs only about 2.5 N.
A sticky gel pad or Command strips under it let you lift the remote one-handed.

Fit check (`order/dock_fit_check.txt`): 31 checks, 0 problems. It covers the remote vs the cradle,
the plug through the remote's USB-C opening (against the real front and back shells), the plug
board, sled, socket board and plate against the body, and all 14 buttons vs the cradle. It also
checks plug depth, front-wall height, the wall left behind the socket slot and the balance.

## Check before you order

These are the things the design assumes that I couldn't confirm from datasheets:

1. **How the module's 2 × 17 header connects.** The gap between the module and our board is the
   module's 3.5 mm standoffs. If the V2 board has bare holes, a male header soldered at both ends
   with its plastic spacer between the boards works. If it ships with a socket or pins already
   fitted, check the height first.
2. **The switch plunger position.** Sources put the D2FC plunger 1.95–3.3 mm from the middle pin.
   The caps' pushers are 3.6 mm slots along the switch so any of those positions works, but print
   one cap and try it on a real switch before printing all 14.
3. **Header pin numbering.** The pinout comes from Waveshare's V2 schematic (connector J8). Check
   pin 1 against the board you receive before soldering.
4. **The IR LED's leads.** The footprint assumes the LED body is 2 mm above the board, centred on the
   hole in the top wall.

## Rebuilding

`./build_all.sh` regenerates the board, routing, fabrication files, shell and pictures from
`layout.py`. Freerouting 2.1 sometimes drops a few wires when it saves; `pcb/repair.py` finds and
routes whatever is left open, and the build stops if DRC still reports an unconnected pad.

The dock is rebuilt from the same `layout.py` and `shell.py`, so a change to the shell is re-checked
against the dock automatically.

Fit check (`order/fit_check.txt`): 321 checks, 0 problems: shells vs PCB, module and switch
bodies, every cap vs the shell, every switch body and every other cap, battery vs back shell.
