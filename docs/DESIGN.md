# Marquee: home theater controller design

## Goals

- One tap starts an **Activity** ("Watch Apple TV", "Movie Night", "Game Mode"). It powers devices on in a set order, waits for slow devices such as projector warm-up, sets inputs and volume, and sets the lights.
- Switching between activities works like a Harmony remote. Devices the new activity shares with the old one stay on, and devices it doesn't need are turned off.
- Devices are reached over **IP first**. **IR and RS-232 go through network bridges** (Broadlink, Global Caché, IP-to-serial servers), so the controller can run anywhere on the LAN. **Bluetooth** works when the controller runs on hardware with BlueZ, such as a Pi.
- Runs as a **Docker container** (Proxmox LXC/VM, TrueNAS app) or natively on a **Raspberry Pi** (systemd).
- A **phone/tablet web app** (installable PWA) served by the controller itself, with live progress over WebSocket.
- Adding a new device type means writing one small Python file.

## Non-goals (v1)

- Cloud accounts or remote access from outside the LAN. Put it behind your VPN or Cloudflare Tunnel if you need that.
- Multi-room / multi-zone audio routing.

## Architecture

```
          Phone / tablet (PWA)                 Home Assistant / scripts
                   │  HTTP + WebSocket                    │ REST
                   ▼                                      ▼
 ┌──────────────────────────────── FastAPI (api.py) ────────────────────────────┐
 │   /api/activities  /api/devices  /api/control  /ws (event stream)             │
 └──────────┬───────────────────────────┬───────────────────────────────────────┘
            │                           │
   ActivityEngine (activities.py)   DeviceManager (devices.py) ◄── EventBus (events.py)
   - sequencing, waits, parallel    - one Driver per device       pushes state + progress
   - switch / stop / all-off        - per-device command lock     to every client
   - cancellation, persistence      - polling, WOL, state cache
            │                           │
            └──────────► Drivers (drivers/*.py) ◄── Transports (TCP line client, UDP, WOL)
                         pjlink · denon · roku · appletv · hue · govee
                         broadlink_ir · globalcache_ir · generic_tcp (RS-232 via IP)
                         generic_http (smart plugs, screens) · bluetooth · mock
```

### Drivers

Every device is an instance of a `Driver` subclass. A driver:

- declares `type_name` (used as `type:` in the config) and a set of `capabilities` (`power`, `input`, `volume`, `mute`, `transport`, `navigation`, `lighting`, `apps`)
- exposes commands as `async def cmd_<name>(self, **args)` methods; the base class discovers them automatically
- keeps a `state` dict with well-known keys (`power` = `on|off|warming|cooling|unknown`, `input`, `volume`, `muted`, `online`) plus anything driver-specific
- implements `refresh()` to poll real state. Drivers that can't read state (IR, Govee fire-and-forget) keep **assumed state** instead

Standard command names (`power_on`, `power_off`, `set_input`, `volume_up`, `volume_down`, `set_volume`, `mute`, `play`, `pause`, `up`, ...) mean activities and the UI work the same across brands. Config-driven drivers (`generic_tcp`, `generic_http`, the IR drivers) let you define any commands you like in YAML. That covers most RS-232 protocols (Epson ESC/VP21, Sony, JVC, Lutron, ...) without writing code.

**Input aliases.** Each device can map friendly names to native codes (`appletv: SIMPLAY`, `hdmi1: "31"`). Activities refer to the friendly names.

**Power-on idempotency.** Drivers skip `power_on` when they know the device is already on. For IR devices that only have a power *toggle*, the assumed state decides whether to send it. This is what keeps devices shared between activities from being switched off by mistake.

**Wake-on-LAN.** Any device with `wake_on_lan: <mac>` gets a magic packet before `power_on` (useful for TVs, Shields and HTPCs whose network stack sleeps).

### Activity engine

An activity has `start` steps, optional `stop` steps, and `controls` (which device gets volume, transport and navigation buttons in the remote UI). Step types:

| Step | Example | Purpose |
|---|---|---|
| command | `{device: avr, command: set_input, args: {input: appletv}}` | Run a device command |
| delay | `{delay: 2}` | Fixed pause |
| wait_for | `{wait_for: {device: projector, key: power, equals: "on", timeout: 90}}` | Poll until a state matches (projector warm-up, AVR boot) |
| parallel | `{parallel: [ ...steps ]}` | Run steps at the same time |

Any step accepts `retries`, `retry_delay`, `continue_on_error`, and `when: {device, key, equals}`.

**Switching from A to B:**
1. Cancel any sequence that is still running.
2. Power off devices that A used and B doesn't, in parallel.
3. Run B's start steps. Devices that are already on skip `power_on`.

**Stop:** runs the activity's `stop` steps, or by default powers off its devices in reverse start order.
**All off:** powers off every device with the `power` capability.

The current activity is saved to `data/state.json`, so a restart doesn't forget what's running.

### Events

Everything goes through an in-process event bus and is streamed to `/ws`:
`device_state`, `activity_status`, `step` (started/ok/failed/skipped), and `log`. The UI uses these for the live progress sheet when an activity starts.

### Security

- Secrets (PJLink password, Hue key, API token) come from environment variables via `${VAR}` substitution in YAML, never hard-coded.
- Optional bearer-token API auth (`MARQUEE_API_TOKEN`). The PWA asks for the token once and keeps it on the device.
- Runs as a non-root user in Docker and under systemd with sandboxing options.

## Deployment notes

| | Raspberry Pi (native) | Docker on Proxmox / TrueNAS |
|---|---|---|
| IP devices | ✅ | ✅ |
| IR / RS-232 via network bridges | ✅ | ✅ |
| Wake-on-LAN, Govee LAN discovery | ✅ | ✅ with `network_mode: host` |
| Bluetooth | ✅ BlueZ | ⚠️ needs a USB BT dongle passed through, plus the host D-Bus socket. Easier on a Pi |
| Direct USB-serial | ✅ | ⚠️ device passthrough |

Recommendation: run it in Docker with host networking. If you need Bluetooth, use a Pi, or run the controller in Docker and a second Marquee instance on a Pi that only exposes the Bluetooth device. Federating instances like that is planned for phase 3.

## Roadmap

- **Phase 1 (this build):** core engine, drivers, REST/WS API, PWA remote, Docker + Pi packaging, tests with simulated devices.
- **Phase 2:** fill in real device models and tune timings; IR learning helper flows in the UI; Home Assistant integration (REST commands / MQTT discovery); scheduled activities.
- **Done:** in-app config editor and activity builder; Remote-app style control; 34 device types; Raspberry Pi 5 appliance image with in-app updates
- **Phase 3:** multi-instance federation, macros on physical remote buttons (an IR receiver on the Pi via `ir-keytable`).
- **Planned:** haptic feedback on iPhone and Android ([#11](https://github.com/lgnstrwbrry/marquee/issues/11)): Vibration API on Android, the iOS 18 switch-control workaround on iPhone, with an on/off setting per phone.
