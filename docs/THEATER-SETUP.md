# Setting up Marquee for this theater

| Device | Driver | Link | One-time setup |
|---|---|---|---|
| JVC DLA-X590R | `broadlink_ir` (or `jvc` LAN) | IR via Broadlink RM4 | Aim the blaster at the projector's front or rear IR sensor |
| LG 65C5 OLED | `webos` | IP + Wake-on-LAN | Enable wake over network; pair once |
| Integra DRX-5.4 | `integra` | eISCP, TCP 60128 | Network Standby = On |
| Apple TV 4K | `appletv` | pyatv | Pair Companion + AirPlay once |
| Zidoo Z9X | `zidoo` | HTTP 9529 + Wake-on-LAN | Wired Ethernet; allow the controller in Control Center |
| Panasonic UB820 | `panasonic_bd` (IR fallback) | HTTP control | Voice Control on, player key |

Give every device a **DHCP reservation**, because the config points at IPs.

## 1. Integra DRX-5.4
1. **Setup → Hardware → Network → Network Standby: On.** Without this, the receiver can't be turned on over the network.
2. Run `python -m marquee.tools eiscp-test <ip>`. You should see `PWR…`, `MVL…`, `SLI…`, `HDO…`.
3. **Check the input codes.** Switch the receiver to each input with its remote and read `SLI` in the eiscp-test output:
   - Apple TV: `appletv: "11"` (STRM BOX)
   - Zidoo: `zidoo: "01"` (CBL/SAT)
   - UB820: `bluray: "10"` (BD/DVD)
   - TV eARC: `tv: "12"`

   If your sources are plugged into different inputs, change these codes.
4. **Check the volume scale.** If `set_volume 40` shows **20** on the front panel, set `volume_resolution: 100`.
5. **Check the HDMI outputs.** With eiscp-test, select Main, then Sub, then Main+Sub on the receiver and note the `HDO` values. The config assumes `01` main, `02` sub, `03` both.

## 2. LG C5
1. **Turn on Wake-on-LAN on the TV.** On the C5 and other 2025 models it's **Settings → Support → IP Control Settings → Wake On LAN**; on older models, **General → Devices → TV On With Mobile → Turn on via Wi-Fi**. Once IP Control is set up, Wake-on-LAN is the only way to turn the TV on over the network.
2. **Set the Wake-on-LAN MAC** under **Settings › LG C5**, using the MAC for the connection the TV actually uses (wired and Wi-Fi are different). Marquee also learns the TV's real MAC whenever the TV is on and wakes that one too, so a wrong entry gets corrected after the TV has been on once while Marquee is running.
3. In Marquee: **Settings › LG C5 › Pair**, then accept the prompt on the TV. The key is stored in the device's private data folder. Leave **Client key** empty. The 8-character code from LG's IP Control menu is for a different protocol and isn't used here.
4. **On Wi-Fi**, also turn on **Always Ready** so the TV's network stays awake in standby. Wired Ethernet wakes more reliably.
5. **Check the input.** The config assumes the receiver feeds **HDMI 2**, the C5's eARC port. If not, change `inputs: {avr: HDMI_2}`.

## 3. Apple TV 4K
**Settings › Apple TV 4K › Pair**, then type the PIN the Apple TV shows. You'll be asked twice: once for Companion (remote, touchpad, keyboard, apps) and once for AirPlay (Now Playing and artwork).
If pairing says it's turned off or refused, open **Settings → AirPlay and HomeKit → Allow Access** on the Apple TV and choose **Anyone on the Same Network** (or **Everyone**) with **Require Password** off. "Only People Sharing This Home" blocks pairing with anything outside your Apple Home. Wake the Apple TV before pairing; a PIN only lasts for one try, so tap **Pair** again after a wrong PIN. If only the first PIN is entered, the remote works but Now Playing doesn't; the Remote tab says so and has a **Pair** button. Some apps don't tell the Apple TV what they're playing; those show just the app's name, or nothing.

On the Apple TV, set **Settings → Remotes and Devices → Control TVs and Receivers: Off** if HDMI-CEC starts fighting the activities (for example, by turning the receiver back on).

## 4. Zidoo Z9X
1. Connect it with **Ethernet**: Wake-on-LAN doesn't work over Wi-Fi.
2. Enable WOL in the Zidoo's power settings. Put the LAN MAC in `ZIDOO_MAC`.
3. Test with `curl http://<ip>:9529/ZidooControlCenter/getModel`, which should return JSON with `"model"`.
4. If keys are rejected, open **Control Center** on the Zidoo and accept or turn off validation.
5. For poster art in Now Playing, add your movie folders to the Zidoo's poster wall (Movie Wall) and let it scrape them. Then play a movie and check that the Remote tab shows the poster, that dragging the progress bar jumps, and that the chapter buttons move between chapters.
5. The config uses `off_mode: standby` so WOL keeps working. A full power-off would stop it from waking.

## 5. Panasonic DP-UB820
Marquee's `panasonic_bd` driver speaks the same HTTP protocol as the Home Assistant
[panasonic_ub](https://github.com/matteoraf/ha-panasonic_ub) integration.
1. On the player: **Player Settings › Network › Voice Control = On**. This enables the HTTP interface, even though Panasonic's voice service itself is gone.
2. **Player Settings › System › Quick Start = On**, so the network stays up in standby. Alternatively, leave it off and set the Wake-on-LAN MAC in Marquee; it wakes the player and waits 2 s before sending Power On.
3. Put the player and Marquee on the **same subnet**.
4. **Stock firmware:** paste the 32-character **player key** into Settings › Panasonic UB820 › Player key. It's stored as a secret.
   - If commands are rejected, set **Key prefix length** to `auto` (openHAB's rule) or `3`.
   - **Modified firmware:** leave the key empty.
5. Press **Test connection**. You should see `player_status` (off / stopped / playing…) and, during playback, the elapsed time.
6. If none of that works on your unit, switch to the commented IR block in `config.theater.yaml` and learn the codes in the app.

## 6. JVC DLA-X590R

### Option A: IR (as configured)
- Put a **Broadlink RM4 mini** (or RM4 pro) in line of sight of the projector, and give it an IP reservation.
- In the **BroadLink app**, open the device, tap **… → Property** and turn off **Lock device**. A locked blaster only talks to the app, so learning and sending fail with an authentication error.
- Codes are **generated from JVC's code table** (`jvc:73:05` = power on, `jvc:73:06` = standby, sent twice). Test each one from **Devices → JVC Projector → Controls**. If any code doesn't work, learn it from the JVC remote:
  `python -m marquee.tools broadlink-learn <broadlink-ip>`, then paste the base64 in place of `jvc:…`.
- **IR limitation:** IR is one-way, so Marquee can't see warm-up or cool-down. If you turn the projector off and back on within about 60 seconds, the JVC ignores the power-on. The projector remembers its last input, so the activities don't change the projector's input.

### Option B: LAN (recommended if you can run a cable)
- Projector menu: **Function → ECO Mode → Off**, so the LAN port stays up in standby. Then set the network to a static IP or DHCP.
- Run `python -m marquee.tools jvc-test <ip>`. It should print `{'power': 'off', 'online': True}`.
- Swap in the commented `type: jvc` block in `config.theater.yaml`. Add `wait_for: {device: projector, key: power, equals: "on", timeout: 120}` to the projector activities if you want them to finish only when the picture is up.
- **The JVC takes only one network client at a time.** If the JVC app, Home Assistant or another controller also polls it, the projector answers `PJ_NG` (busy) and Marquee has to wait its turn. Marquee retries for a few seconds before calling it offline, but leave only one controller connected for reliable control.
- Marquee keeps one connection open briefly so a status check needs one handshake, spaces new connections at least 0.75 s apart, and backs off when the projector says it's busy. While the projector is warming up or cooling down it often doesn't answer at all; Marquee keeps the last known state instead of showing it offline.
- **RS-232** works too, with the same driver and `transport: serial` through an IP-to-serial bridge (19200 8N1, crossover cable).

## 7. SMSL amplifier (IR through a Broadlink)

SMSL remotes send **extended NEC** codes, which code tables list as 32-bit values such as
`482C807F:NEC:32`. Paste them as they are, or as `nec32:482C807F`. The remote has three code
sets (A, B and C), so two SMSL units in one room don't answer each other. Start with set A and
switch to B or C if the amp doesn't respond.

```yaml
- id: amp
  name: SMSL Amp
  type: broadlink_ir
  host: 192.168.1.40          # the RM4 mini; one blaster can drive several devices in view
  codes:
    power_toggle: "482C807F:NEC:32"   # rename to power_on if it only turns the amp on
    volume_up:    "482C40BF:NEC:32"   # DIAL UP
    volume_down:  "482C609F:NEC:32"   # DIAL DOWN
    mute_toggle:  "482C906F:NEC:32"
    input_next:   "482CE01F:NEC:32"   # INPUT
    eq:           "482C10EF:NEC:32"
    dial_left:    "482CC03F:NEC:32"
    dial_right:   "482CA05F:NEC:32"
    dial_press:   "482C20DF:NEC:32"   # DIAL MIDDLE
```

Set B is the same with `48AC` in place of `482C`, set C with `486C`. Test each code from
**Devices → SMSL Amp → Controls**. Because the amp only has a power toggle, Marquee tracks
whether it thinks the amp is on; if they disagree, use **Power on/off** with force, or the sync
button.

## Activities in config.theater.yaml

| Activity | Display | Receiver | Source |
|---|---|---|---|
| Apple TV · Projector | JVC (HDMI out **sub**) | STRM BOX, volume 45 | Apple TV |
| Movie Night · Zidoo | JVC (HDMI out **sub**) | CBL/SAT, volume 45 | Zidoo |
| Blu-ray · Projector | JVC (HDMI out **sub**) | BD/DVD, volume 45 | UB820 |
| Apple TV · TV | LG HDMI 2 (HDMI out **main**) | STRM BOX | Apple TV |
| Zidoo · TV | LG HDMI 2 (HDMI out **main**) | CBL/SAT | Zidoo |
| Blu-ray · TV | LG HDMI 2 (HDMI out **main**) | BD/DVD | UB820 |
| LG TV Apps | LG, its own apps | TV (eARC) | none |

When you switch, the receiver stays on. The display and source the new activity doesn't use are turned off.

## Bring-up order
1. Run `marquee --config config.yaml --check`. It validates everything and reports devices with missing settings.
2. Start Marquee and open **Devices**. Power each device on and off individually, and try the inputs.
3. Run each activity. Tune the `delay` and `retries` values if a device needs longer to boot. The DRX-5.4 and LG are the usual suspects.
