# Marquee on a Raspberry Pi 5 (appliance image)

Flash the image, plug the Pi in, open **http://marquee.local**. Nothing to install, no command line. FPP works the same way.

## What's on the image

- **Raspberry Pi OS Lite 64-bit (Trixie)** plus Marquee, built with the official `pi-gen` tool.
- Marquee runs as an unprivileged `marquee` service on **port 80**. Hostname is `marquee`, advertised over mDNS, so the app is at `http://marquee.local`.
- **Settings › System** handles everything else: Wi-Fi and static IPs, hostname, time zone, SSH, software updates, OS updates, backup/restore, logs, reboot and shutdown.
- **Setup Wi-Fi:** if the Pi can't reach a network about a minute after boot, it starts a Wi-Fi network called **Marquee-Setup** (password `marqueesetup`). Join it and open **http://10.42.0.1**, then pick your Wi-Fi under System › Network. Ethernet just works.
- **Watchdogs:** the Pi's hardware watchdog reboots a hung system, and systemd restarts Marquee if its event loop stops responding.
- **SD-card friendly:** logs are capped at 64 MB.

## Security model

- The web service has **no root access** (`NoNewPrivileges`, read-only system, writes only to `/var/lib/marquee`).
- System changes go through `marquee-system`, a small root helper started per request over a local socket that only the `marquee` group can open. It accepts a fixed list of commands and validates every argument. Examples: Wi-Fi passwords are written to a 0600 NetworkManager file and never appear on a command line; update files must sit in the updates folder and match their SHA-256.
- **SSH is off.** Turn it on in System with your public key. Login is key-only, as `admin`, with password login disabled. The `admin` password is random and never published.
- **Create an access token** (System › Access) so only your devices can use the controller.

## Flashing

**Option 1: Raspberry Pi Imager with customization (recommended).** In Imager: **App Options › Content Repository › Use custom URL** →
`https://github.com/<you>/marquee/releases/latest/download/marquee-imager.json`
Choose *Raspberry Pi 5 → Marquee*. Imager can then pre-set Wi-Fi, hostname, time zone and an SSH key.

**Option 2:** download `marquee-<version>-arm64.img.xz` from the release and use Imager's *Use custom*.

## In-app updates

System › Software update › **Check for updates** reads your repository's GitHub Releases.

1. The Pi downloads the new wheel and checks it against `SHA256SUMS`.
2. The root helper installs it into a **new, separate version folder** and switches to it. The previous version stays on disk.
3. Marquee restarts. If the new version doesn't report healthy within 2 minutes, the helper **rolls back automatically**. You can also roll back by hand.

The update source is set at build time (`MARQUEE_UPDATE_REPO`, from the repo that built the image). You can override it with `server.update_repo: owner/repo` in config. Use `server.update_channel: beta` to get pre-releases.

## Building a release (GitHub Actions)

First bump the version in `marquee/__init__.py` and `pyproject.toml` and push to main. Then
either:

- **From the GitHub app or the website:** Actions → **Publish release** → **Run workflow**. It tags
  the latest main as `v<version>` itself, so the tag always matches, and refuses to run if that
  version is already released. From a terminal: `gh workflow run publish.yml`.
- **Or push a tag yourself:** `git tag v0.4.9 && git push --tags`.

`.github/workflows/release.yml` then:
1. runs the tests and builds the wheel,
2. builds the image on a native arm64 runner (`ubuntu-24.04-arm`) with `usimd/pi-gen-action@v2`, using `stage0 stage1 stage2 ./image/stage-marquee`,
3. publishes the wheel, `SHA256SUMS`, `marquee-<ver>-arm64.img.xz` and `marquee-imager.json` to a GitHub Release.

A pre-release tag (`v0.5.0b1`) becomes a GitHub pre-release, and only `beta`-channel controllers pick it up.

The custom pi-gen stage is in `image/stage-marquee/`:

| File | Purpose |
|---|---|
| `00-packages/00-packages` | apt packages: python3-venv, NetworkManager, avahi, bluez, build tools |
| `01-marquee/00-run.sh` | copies services, helper, config into the image |
| `01-marquee/01-run-chroot.sh` | creates the `marquee` user, installs the wheel into `/opt/marquee/versions/<ver>`, enables services |
| `files/marquee.service` | the hardened app service (port 80, watchdog) |
| `files/marquee-system*` | root helper + its socket |
| `files/marquee-hotspot.service` | setup Wi-Fi when there's no network |

## Not yet included

- Read-only root filesystem (overlayfs). It needs a separate data partition so your settings survive, and is planned next.
- Captive-portal redirect on the setup Wi-Fi. For now, open http://10.42.0.1 by hand.
