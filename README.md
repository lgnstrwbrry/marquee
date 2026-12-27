# Marquee: home theater controller

Marquee runs **Activities** like "Watch Apple TV", "Game Mode" or "Music" with one tap. Each activity powers devices on in order, waits for the projector to warm up, sets inputs and volume, and dims the lights. You control it from a phone web app (installable PWA), and it runs on a **Raspberry Pi** or in **Docker** (Proxmox, TrueNAS).

Design details are in [docs/DESIGN.md](docs/DESIGN.md). Setup for this theater (JVC X590R, LG C5, Integra DRX-5.4, Apple TV 4K, Zidoo Z9X) is in [docs/THEATER-SETUP.md](docs/THEATER-SETUP.md) and `config.theater.yaml`.

## Quick start (demo, no hardware)

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
marquee --config config.demo.yaml       # open http://localhost:8080
pytest                                   # 97 tests with fake PJLink, Denon, JVC, eISCP servers
marquee --config config.theater-demo.yaml   # your theater's activities, simulated
```

## Supported devices

| Category | `type:` | Brands / models | Link |
|---|---|---|---|
| **Projectors** | `jvc` | JVC D-ILA (DLA-X/RS/NX/NZ) | LAN 20554 / RS-232 |
| | `epson` | Epson Home Cinema / Pro Cinema / LS | ESC/VP.net 3629 |
| | `sony_projector` | Sony VPL-XW / VW (ADCP) | TCP 53595 |
| | `benq` | BenQ W / HT / TK / V | RS-232 over LAN 8000 |
| | `optoma` | Optoma UHD | telnet 23 |
| | `pjlink` | Any PJLink projector (NEC, Panasonic, Hitachi, Canon…) | TCP 4352 |
| **TVs** | `webos` | LG webOS (OLED C/G/B…) | WebSocket + WoL, in-app pairing |
| | `samsung` | Samsung Tizen 2016+ (QN, S90/S95, The Frame) | WebSocket 8002 + WoL, in-app pairing |
| | `sony_bravia` | Sony Bravia | REST + IRCC (PSK) |
| | `roku` | Roku TVs (TCL, Hisense…) and players | ECP 8060 |
| | `androidtv` | Google TV / Android TV sets | Android TV Remote v2, in-app pairing |
| **Receivers** | `integra` / `onkyo` / `pioneer` | Integra, Onkyo, Pioneer | eISCP 60128 |
| | `denon` / `marantz` | Denon, Marantz | telnet 23 |
| | `yamaha` | Yamaha RX-A / RX-V / CX-A | MusicCast YXC HTTP |
| | `anthem` | Anthem MRX / AVM / STR | TCP 14999 |
| | `nad` | NAD T 758/778, M10, C 658… | telnet 23 |
| **Speakers** | `sonos` | Sonos soundbars and speakers (Ray, Beam, Arc, Era, One, Play:1…): TV input, volume slider, favourites, grouping, now playing | local UPnP 1400 (no cloud) |
| **Disc players** | `panasonic_bd` | Panasonic UB820/UB9000/UB420, DMP-BDT | HTTP (see note) |
| | `oppo` | Oppo UDP-203/205, Magnetar, Reavon | TCP 23 |
| **Media players** | `appletv` | Apple TV (touchpad, keyboard, now playing, apps) | pyatv, in-app pairing |
| | `androidtv` | Nvidia Shield, Chromecast with Google TV | Android TV Remote v2 |
| | `firetv` | Fire TV / Fire TV Stick / Cube | ADB |
| | `zidoo` | Zidoo Z9X, Z10, Z20, Z30… | HTTP 9529 + WoL |
| | `kodi` | Kodi (CoreELEC, LibreELEC, OSMC) | JSON-RPC |
| **Lighting** | `hue`, `govee` | Philips Hue, Govee | local APIs |
| **IR** | `broadlink_ir`, `globalcache_ir` | Anything with a remote; **learn codes in the app**, use generated `jvc:`/`nec:` codes, or paste 32-bit NEC values from a code table (`nec32:482C807F` or `482C807F:NEC:32`) | IP → IR |
| **Generic** | `generic_tcp`, `generic_http` | RS-232 via IP-serial bridges, smart plugs, screens | TCP / HTTP |
| | `bluetooth` | BT speakers / headphones | BlueZ |

Panasonic UHD players: turn on Voice Control (it enables the HTTP interface). Stock firmware also needs the 32-character player key; modified firmware works without one. The protocol matches the Home Assistant panasonic_ub integration. IR through a Broadlink is the fallback.

Adding a brand usually takes 100–200 lines: subclass `Driver`, declare `options_schema` (the Settings form is generated from it), write `cmd_*` methods and `refresh()`. Ones that need pairing implement `pair_start/pair_finish`; the Settings page shows a **Pair** button.

Any device can also have `wake_on_lan: <mac>`, which sends a magic packet before `power_on`.

**Adding a driver:** subclass `marquee.drivers.base.Driver`, set `type_name` and `capabilities`, and write `async def cmd_<name>(...)` methods. Drop the `.py` file into `data/plugins/` (or publish it as a package with a `marquee.drivers` entry point). The PJLink driver is about 150 lines and is a good template.

## Editing in the app

The **Settings** tab adds and edits devices, inputs, activities and secrets without touching YAML:

- **Device forms** are generated from each driver: connection fields, input presets (Integra SLI codes, JVC HDMI codes, webOS HDMI ids…), and IR code tables. A **Test connection** button tries the settings before you save.
- **Activity builder:** steps (command, delay, wait-for, parallel groups), retries, custom stop sequences, remote button routing and quick buttons.
- **Safe saves:** every change is validated against the full config before writing, the previous file is backed up to `data/config-backups/` (last 30 kept, restorable from Advanced), comments and formatting in `config.yaml` are preserved, and the controller reloads live. If someone else saved in between, you get a conflict message instead of overwriting their change.
- **Secrets:** anything typed into a password field goes to `data/secrets.json` (mode 600) and the config gets a `${REFERENCE}` instead. Secrets are never sent back to the browser.
- **Advanced:** edit the raw YAML, reload from disk, restore backups.

Set `MARQUEE_API_TOKEN` so only people with the token can change settings, or turn editing off with `server.config_editing: false`.

## Icons

Every device and activity has an icon: 37 built-in ones (projector, receiver, disc player, streamer, popcorn, kids, late night…), or **upload your own image** (PNG, JPEG or WebP up to 512 KB) in **Settings › (device or activity) › Icon**. Devices default to an icon for their type. Uploaded images are stored in `data/icons/`, included in backups, and checked by their actual content (not the file name), so only real images are accepted.

```yaml
- id: bluray
  icon: disc                         # built-in
- id: appletv
  icon: custom:4da456e087cadce9.png  # uploaded (set by the picker)
```

## Activities

```yaml
activities:
  - id: appletv
    name: Watch Apple TV
    icon: tv                      # play, tv, film, projector, game, music, moon, headphones, sports
    start:
      - parallel:                 # these run at the same time
          - {device: projector, command: power_on, retries: 2}
          - {device: avr, command: power_on}
          - {device: lights, command: scene, args: {scene: preshow}, continue_on_error: true}
      - wait_for: {device: avr, key: power, equals: "on", timeout: 20}
      - {device: avr, command: set_input, args: {input: appletv}}
      - {device: avr, command: set_volume, args: {level: 45}}
      - wait_for: {device: projector, key: power, equals: "on", timeout: 120}
      - {device: projector, command: set_input, args: {input: hdmi1}, retries: 3, retry_delay: 3}
      - {delay: 1}
      - {device: lights, command: scene, args: {scene: movie}}
    stop: [...]                   # optional; default = power off in reverse order
    controls: {volume: avr, transport: appletv, navigation: appletv}
    buttons:                      # quick buttons on the remote screen
      - {label: Lights up, device: lights, command: scene, args: {scene: intermission}}
```

- **Switching** works like a Harmony remote, within a room. Devices the new activity doesn't use are turned off; shared devices stay on, and their `power_on` is skipped.
- **Rooms:** every room runs its own activity, so starting a movie in the theater doesn't stop the
  living room. Give devices a **Room** in Settings. An activity's room comes from its devices, or
  set it on the activity; one whose devices span rooms (whole-house music, say) runs on its own. A
  room never switches off a device another room's running activity is using (a shared amp or
  receiver); the step shows as skipped with the reason. Each phone or tablet picks its room the first
  time (tap the room name at the top to change it, or choose **All rooms**) and then shows only that
  room's activities, devices and remote. To pin a home-screen icon to a room, open
  `http://<marquee>/?room=Theater` and add that to the home screen. The API takes `?room=` on
  `/api/activity/stop`, `/api/activity/cancel`, `/api/all-off` and `/api/remote/...`; without it,
  stop and all-off act on every room.
  Give a room an icon under **Settings → Devices → Rooms**: a built-in one or your own image.
- **Fix:** if a device didn't turn on or didn't switch input, tap **Fix** under the sign
  (also on the remote, and on the progress sheet when a step failed). Pick the device and Marquee
  sends its start commands again, including power on even if it thinks the device is already on;
  or resend the whole start sequence. Devices that are only the activity's volume, playback or navigation device (no step
  turns them on) are included too, with a forced power on. Under each device, **Send a code…**
  sends any one of its commands again (handy for IR: a learned code that didn't land), and for IR
  devices you can correct Marquee's guess of whether it's on. `GET /api/activities/{id}/fix` lists what would be resent,
  `POST` it (optionally `{"device": "projector"}`) to do it.
- **Inputs:** when an activity step switches input, pick it from a list instead of typing a
  code. The list has the names you gave the device's inputs, the device type's standard inputs
  and, while the device is on, the names set on the device itself: LG webOS, Integra/Onkyo/Pioneer
  (from the receiver's input list), Sony Bravia, PJLink projectors (the inputs it actually has) and
  learned IR codes named like inputs (`input_hdmi1`, `hdmi2`...). Tap ↻ to ask the device again;
  **Other…** takes any code. Each device's **Controls** in the Devices tab has the same list for
  switching by hand. API: `GET /api/devices/{id}/inputs`.
- **Styles:** what the app is made of. **Marquee** (the lit theatre sign), **Glassmorphism**, or a decade:
  **1960s** (teak, brass and a tuning dial), **1970s** (corduroy, aluminum and needle meters), **1980s** (neon,
  laminate and video tapes), **1990s** (see-through plastic, an LCD and CDs) or **2000s** (piano black, chrome
  and gel). Under **Settings → System → Appearance**. Each phone can pick its own; **Use … on every phone** sets the default
  (`server.style` in the config). Each one is a file in `marquee/web/styles/`, on top of `base.css`.
- **Color themes** go with the Marquee style: Marquee (amber), Midnight, Velvet, Emerald, Lagoon, Drive-in, Neon, Silver screen,
  OLED black, Lights out (deep red only, easy on dark-adapted eyes), Daylight and Popcorn, under
  **Settings → System → Appearance**. Palettes live in `marquee/web/theme.js`. Each phone can pick its own; **Use … on every phone** sets
  the default (`server.theme` in the config).
- **Steps** support `retries`, `retry_delay`, `continue_on_error`, `label`, and `when: {device, key, equals}`.
- Starting a new activity **cancels** one that's still running. The current activity survives restarts.

## Deploy

### Docker (Proxmox / TrueNAS)

```bash
mkdir -p config data
cp config.theater.yaml config/config.yaml   # or config.example.yaml
cp .env.example .env                        # API token (+ any secrets you prefer in env)
docker compose up -d --build                # http://<host>:8080
```

Host networking is used so Wake-on-LAN, Govee and Apple TV discovery work. For Bluetooth, uncomment the `/run/dbus` mount; the host needs BlueZ and a Bluetooth adapter. On Proxmox, run it in a VM or an LXC with Docker. On TrueNAS SCALE, use a custom app with the same compose file.

### Raspberry Pi 5 appliance image (recommended)

Flash the release image like FPP and open **http://marquee.local**. Wi-Fi, updates, SSH, backups and everything else are handled in **Settings › System**, with in-app updates from GitHub (with automatic rollback). See [docs/APPLIANCE.md](docs/APPLIANCE.md); images are built by `.github/workflows/release.yml` when you push a `v*` tag.

### Raspberry Pi (install on an existing Raspberry Pi OS)

```bash
git clone <your repo> marquee && cd marquee
sudo ./deploy/install-pi.sh           # venv in /opt/marquee, config in /etc/marquee, systemd unit
sudo nano /etc/marquee/config.yaml /etc/marquee/marquee.env
sudo systemctl start marquee
```

On your phone, open `http://<pi-ip>:8080` and use **Add to Home Screen**.

## Remote screen

The Remote tab follows the iOS Remote app: a **touchpad** (true swipe gestures on Apple TV, arrow keys elsewhere; tap = select, press-and-hold = long select), **Menu/Back** and **TV/Home** (hold for Control Center on Apple TV), **Now Playing** with artwork, progress and scrubbing, ±10 s skips, a **keyboard** that mirrors text to the Apple TV as you type (and pops up automatically when the Apple TV asks for text), and an **app launcher**. Pairing for Apple TV, LG, Samsung, Android TV and Fire TV happens in **Settings › device › Pair**, and IR codes can be **learned** in the app.

**Which devices it drives.** For a running activity, the remote uses the activity's **Remote** devices (Settings › activity › Volume / Play-pause / Navigation). Any you leave empty are worked out from the devices the activity turns on: the best source (Apple TV, Zidoo, disc player) for the touchpad, playback and Now Playing, and the receiver (or else the TV) for volume.

**Scan network.** Settings → Devices → **Scan network** finds the gear on the Pi's subnet in about 10 seconds: IP, MAC, brand and, where the device announces itself (UPnP, mDNS, Integra/Onkyo, BroadLink), its name and model. Each result gets a suggested device type. **Add** opens a new device with the type, IP and name filled in. For devices already in Marquee, the scan offers **Update IP** when one has moved, and **Save MAC** to fill in Wake-on-LAN on TVs and players that support it. Nothing is saved until you tap Save. It only scans when you ask, needs no root, and in Docker needs host networking (the bundled compose file has it). MACs and names only come from the Pi's own subnet; devices that are off or in deep standby may not answer.

**Volume slider.** Under the volume buttons, a slider sets the level directly on devices that take an absolute level (Integra, Denon/Marantz, Yamaha, Anthem, NAD, LG webOS, Sony Bravia). It covers the device's own range, capped by its `max_volume` safety limit, and sends once when you let go. IR devices such as an amp on a BroadLink only have up/down, so they keep the buttons.

**Getting around.** The sign at the top of Activities shows what's on: tap it for the remote, or use Fix and Turn off under it. Its bulbs chase while something is starting. Start an activity and its remote opens right away, with the progress on top; if something fails, the problem stays on screen with Fix. After an update, open phones load the new app by themselves. Opening the app while an activity is on goes straight to its remote, Off on the remote returns to Activities, and tapping the status at the top jumps to the remote from anywhere. The activity log is under Settings → System → Logs.

**Zidoo.** While the Zidoo's built-in player is playing, Now Playing shows the movie or show name, the year (or season and episode) and the **poster** from the Zidoo's own poster wall, with scrubbing, ±10 s and **previous/next chapter** buttons. Chapters use the Zidoo's chapter command where the firmware has it; older firmware rejects that ("InvalidURL"), so Marquee switches to the player's Next/Previous keys, which move by chapter during playback. A file that isn't in the Zidoo's library still shows its file name and progress, just without a poster. Any activity that includes a Zidoo gets its **Menu** and **Pop-up** (disc pop-up menu) buttons: on the button row when the Zidoo is the Navigation device, otherwise as "Zidoo menu" and "Zidoo pop-up menu" buttons under the remote.

**Device remote.** A row of chips at the top of the Remote tab lets you control any single device directly, with or without an activity running. The **Remote** button in each device's Controls on the Devices tab opens the same screen.

## Device setup helpers

```bash
python -m marquee.tools pjlink-test 192.168.1.50 [password]   # check a projector
python -m marquee.tools hue-pair 192.168.1.20                  # press the link button first
python -m marquee.tools broadlink-learn 192.168.1.40           # learn an IR code (base64); turn off "Lock device" in the BroadLink app first
python -m marquee.tools wol 00:11:22:33:44:55
python -m marquee.tools webos-pair 192.168.1.30                # accept on the LG TV
python -m marquee.tools jvc-test 192.168.1.50                  # JVC over LAN
python -m marquee.tools eiscp-test 192.168.1.60                # Integra/Onkyo status dump
atvremote --scan && atvremote --id <id> --protocol companion pair   # Apple TV credentials
marquee --config config.yaml --check                           # validate config & driver options
```

## API

All endpoints except `/api/health` and `/api/info` require `Authorization: Bearer $MARQUEE_API_TOKEN` when a token is set. Interactive docs are at `/docs`.

| Method | Path | |
|---|---|---|
| GET | `/api/status` | everything: activity state, devices, activities |
| POST | `/api/activities/{id}/start[?wait=true]` | start or switch |
| POST | `/api/activity/stop` · `/api/activity/cancel` · `/api/all-off` | |
| POST | `/api/devices/{id}/commands/{command}` | body = args JSON |
| POST | `/api/remote/{action}` | volume/nav/transport routed to the current activity's devices |
| POST | `/api/config/reload` | re-read YAML without restarting |
| GET/POST/PUT/DELETE | `/api/config…` | config editing used by the Settings tab (devices, activities, reorder, secrets, raw, backups, test) |
| WS | `/ws?token=…` | live `device_state`, `activity_status`, `step`, `log` events |

These endpoints make Home Assistant integration simple: use `rest_command` to start activities and a REST sensor on `/api/status`.

## Status

The engine, API, UI and the PJLink, Denon, Roku, Hue, generic TCP/HTTP, IR and Wake-on-LAN code paths are covered by tests against simulated devices. The JVC, Integra, Zidoo and webOS drivers are tested against simulated devices built from each vendor's protocol docs. The Apple TV (pyatv), LG (aiowebostv) and Broadlink drivers were checked against the installed libraries' actual signatures, and generated IR codes encode byte-for-byte the same as python-broadlink. None of them have been run against real hardware yet, so test each one when you connect your gear (THEATER-SETUP.md has a checklist).
