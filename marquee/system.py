"""System management: appliance info, software updates from GitHub Releases,
network/hostname/time zone/SSH/power (through the root helper), backup/restore
and the API access token.

On the Raspberry Pi image, privileged actions go to ``marquee-system``, a small
root helper started per request by systemd socket activation on
``/run/marquee-system.sock`` (group ``marquee`` only). The Marquee service
itself stays unprivileged (NoNewPrivileges, no sudo).
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import platform
import re
import secrets as pysecrets
import shutil
import tarfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import Response

from . import __version__

if TYPE_CHECKING:  # pragma: no cover
    from .api import Controller

HELPER_SOCKET = os.environ.get("MARQUEE_SYSTEM_SOCKET", "/run/marquee-system.sock")
WHEEL_RE = re.compile(r"^marquee-(\d+\.\d+\.\d+(?:[ab]\d+|rc\d+)?)-py3-none-any\.whl$")


def parse_version(v: str) -> tuple:
    """'v1.2.3', '1.2.3b1' -> sortable tuple (pre-releases sort before finals)."""
    m = re.match(r"^v?(\d+)\.(\d+)\.(\d+)(?:(a|b|rc)(\d+))?", v.strip())
    if not m:
        return (0, 0, 0, 0, "", 0)
    major, minor, patch, pre, pren = m.groups()
    return (int(major), int(minor), int(patch), 0 if pre else 1, pre or "", int(pren or 0))


def is_appliance() -> bool:
    return os.environ.get("MARQUEE_APPLIANCE") == "1" and Path(HELPER_SOCKET).exists()


async def helper(cmd: str, timeout: float = 60, **args: Any) -> Any:
    """Send one request to the root helper; returns its ``result``."""
    if not Path(HELPER_SOCKET).exists():
        raise HTTPException(501, "system management is only available on the Marquee Raspberry Pi image")
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(HELPER_SOCKET), 5)
        writer.write((json.dumps({"cmd": cmd, "args": args}) + "\n").encode())
        await writer.drain()
        raw = await asyncio.wait_for(reader.read(), timeout)
        writer.close()
    except (OSError, asyncio.TimeoutError) as e:
        raise HTTPException(502, f"system helper unavailable: {e}") from e
    try:
        resp = json.loads(raw.decode() or "{}")
    except ValueError as e:
        raise HTTPException(502, "bad reply from system helper") from e
    if not resp.get("ok"):
        raise HTTPException(400, resp.get("error") or "system helper failed")
    return resp.get("result")


def _read(path: str) -> str | None:
    try:
        return Path(path).read_text().strip().strip("\x00")
    except OSError:
        return None


def system_info() -> dict[str, Any]:
    info: dict[str, Any] = {
        "version": __version__,
        "appliance": is_appliance(),
        "hostname": platform.node(),
        "python": platform.python_version(),
        "model": _read("/proc/device-tree/model"),
        "os": None,
        "uptime": None,
        "temperature": None,
        "disk": None,
    }
    osr = _read("/etc/os-release") or ""
    m = re.search(r'^PRETTY_NAME="?([^"\n]+)', osr, re.M)
    info["os"] = m.group(1) if m else platform.platform()
    up = _read("/proc/uptime")
    if up:
        info["uptime"] = int(float(up.split()[0]))
    t = _read("/sys/class/thermal/thermal_zone0/temp")
    if t and t.isdigit():
        info["temperature"] = round(int(t) / 1000, 1)
    try:
        du = shutil.disk_usage("/")
        info["disk"] = {"total": du.total, "used": du.used, "free": du.free}
    except OSError:
        pass
    return info


class Updater:
    """Checks GitHub Releases for a newer wheel and hands it to the helper to install."""

    def __init__(self, ctl: "Controller") -> None:
        self.ctl = ctl
        self.downloads = ctl.data_dir / "updates"

    @property
    def repo(self) -> str | None:
        return self.ctl.config.server.update_repo or os.environ.get("MARQUEE_UPDATE_REPO")

    @property
    def channel(self) -> str:
        return self.ctl.config.server.update_channel or os.environ.get("MARQUEE_UPDATE_CHANNEL", "stable")

    async def latest(self) -> dict[str, Any]:
        if not self.repo or "/" not in self.repo:
            raise HTTPException(409, "no update repository configured (server.update_repo: owner/repo)")
        url = f"https://api.github.com/repos/{self.repo}/releases?per_page=15"
        async with httpx.AsyncClient(timeout=15, headers={"Accept": "application/vnd.github+json"}) as c:
            try:
                r = await c.get(url)
                r.raise_for_status()
                releases = r.json()
            except (httpx.HTTPError, ValueError) as e:
                raise HTTPException(502, f"could not reach GitHub: {e}") from e
        best = None
        for rel in releases:
            if rel.get("draft") or (rel.get("prerelease") and self.channel != "beta"):
                continue
            wheel = next((a for a in rel.get("assets", []) if WHEEL_RE.match(a["name"])), None)
            sums = next((a for a in rel.get("assets", []) if a["name"] == "SHA256SUMS"), None)
            if not wheel or not sums:
                continue
            ver = WHEEL_RE.match(wheel["name"]).group(1)
            if best is None or parse_version(ver) > parse_version(best["version"]):
                best = {"version": ver, "tag": rel.get("tag_name"), "name": rel.get("name"), "notes": rel.get("body") or "",
                        "published": rel.get("published_at"), "wheel": wheel, "sums": sums, "url": rel.get("html_url")}
        if best is None:
            return {"current": __version__, "available": False, "repo": self.repo, "channel": self.channel}
        newer = parse_version(best["version"]) > parse_version(__version__)
        return {"current": __version__, "available": newer, "repo": self.repo, "channel": self.channel,
                "latest": {k: best[k] for k in ("version", "tag", "name", "notes", "published", "url")},
                "_assets": {"wheel": best["wheel"]["browser_download_url"], "wheel_name": best["wheel"]["name"],
                            "sums": best["sums"]["browser_download_url"]}}

    async def install(self, version: str | None = None) -> dict[str, Any]:
        info = await self.latest()
        if not info.get("latest"):
            raise HTTPException(404, "no release found")
        if version and info["latest"]["version"] != version:
            raise HTTPException(409, f"latest release is {info['latest']['version']}, not {version}")
        assets = info["_assets"]
        self.downloads.mkdir(parents=True, exist_ok=True)
        dest = self.downloads / assets["wheel_name"]
        async with httpx.AsyncClient(timeout=120, follow_redirects=True) as c:
            sums = (await c.get(assets["sums"])).text
            expected = next((ln.split()[0] for ln in sums.splitlines()
                             if ln.strip().endswith(assets["wheel_name"])), None)
            if not expected or not re.fullmatch(r"[0-9a-f]{64}", expected):
                raise HTTPException(502, "release has no checksum for the wheel")
            h = hashlib.sha256()
            async with c.stream("GET", assets["wheel"]) as r:
                r.raise_for_status()
                with dest.open("wb") as f:
                    async for chunk in r.aiter_bytes():
                        h.update(chunk)
                        f.write(chunk)
        if h.hexdigest() != expected:
            dest.unlink(missing_ok=True)
            raise HTTPException(502, "downloaded update failed its checksum; not installed")
        await helper("update-start", wheel=str(dest), sha256=expected)
        return {"ok": True, "installing": info["latest"]["version"]}


BACKUP_FILES = ("config.yaml", "secrets.json", "state.json")


def make_backup(ctl: "Controller") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        def add(path: Path, arcname: str) -> None:
            if path.exists():
                tar.add(path, arcname=arcname, recursive=True)

        if ctl.store:
            add(ctl.store.path, "config.yaml")
        add(ctl.data_dir / "secrets.json", "secrets.json")
        add(ctl.data_dir / "state.json", "state.json")
        add(ctl.data_dir / "devices", "devices")
        add(ctl.data_dir / "icons", "icons")
        meta = json.dumps({"version": __version__, "created": time.time(), "hostname": platform.node()}).encode()
        ti = tarfile.TarInfo("marquee-backup.json")
        ti.size = len(meta)
        tar.addfile(ti, io.BytesIO(meta))
    return buf.getvalue()


async def restore_backup(ctl: "Controller", blob: bytes) -> dict[str, Any]:
    if not ctl.store:
        raise HTTPException(409, "no config file to restore into")
    try:
        tar = tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz")
    except tarfile.TarError as e:
        raise HTTPException(422, "not a Marquee backup (.tar.gz)") from e
    with tar:
        members = tar.getmembers()
        for m in members:  # strict allow-list: no absolute paths, traversal, links or devices
            name = m.name
            ok = (name in BACKUP_FILES or name == "marquee-backup.json" or name == "devices"
                  or re.fullmatch(r"devices/[a-z0-9_\-]{1,48}(/[A-Za-z0-9_.\-]{1,64})?", name)
                  or name == "icons" or re.fullmatch(r"icons/[0-9a-f]{16}\.(png|jpg|webp)", name))
            if not ok or not (m.isfile() or m.isdir()) or ".." in name.split("/"):
                raise HTTPException(422, f"unexpected file in backup: {name}")
        if "marquee-backup.json" not in [m.name for m in members]:
            raise HTTPException(422, "not a Marquee backup")
        files = {m.name: tar.extractfile(m).read() for m in members if m.isfile()}  # type: ignore[union-attr]
    if "config.yaml" in files:
        ctl.store.put_raw(files["config.yaml"].decode("utf-8"), None)  # validates + backs up current
    data = ctl.data_dir
    for name, content in files.items():
        if name in ("config.yaml", "marquee-backup.json"):
            continue
        target = data / name
        target.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(content)
    await ctl.reload()
    return {"ok": True, "restored": sorted(files)}


def router(ctl: "Controller", auth: list) -> APIRouter:
    r = APIRouter(prefix="/api/system", dependencies=auth)
    updater = Updater(ctl)

    @r.get("/info")
    async def info():
        out = system_info()
        out["update_repo"] = updater.repo
        out["update_channel"] = updater.channel
        out["auth_enabled"] = bool(ctl.config.server.api_token)
        if out["appliance"]:
            try:
                out["network"] = await helper("net-status")
                out["ssh"] = await helper("ssh-status")
                out["timezone"] = await helper("timezone-get")
            except HTTPException:
                pass
        return out

    # -- updates --------------------------------------------------------------
    @r.get("/update/check")
    async def update_check():
        res = await updater.latest()
        res.pop("_assets", None)
        return res

    @r.post("/update/install")
    async def update_install(body: dict[str, Any] | None = Body(default=None)):
        if not is_appliance():
            raise HTTPException(501, "in-app updates are for the Raspberry Pi image; use docker compose pull / pip elsewhere")
        return await updater.install((body or {}).get("version"))

    @r.get("/update/status")
    async def update_status():
        try:
            return json.loads((ctl.data_dir / "update-status.json").read_text())
        except (OSError, ValueError):
            return {"state": "idle", "version": __version__}

    @r.post("/update/rollback")
    async def update_rollback():
        return await helper("update-rollback")

    # -- network / host -------------------------------------------------------
    @r.get("/wifi/scan")
    async def wifi_scan():
        return await helper("wifi-scan", timeout=30)

    @r.post("/wifi/connect")
    async def wifi_connect(body: dict[str, Any] = Body(...)):
        return await helper("wifi-connect", timeout=60, ssid=str(body.get("ssid", "")), password=str(body.get("password", "")))

    @r.post("/network/ip")
    async def network_ip(body: dict[str, Any] = Body(...)):
        return await helper("net-set", timeout=45, **{k: body.get(k) for k in ("interface", "method", "address", "gateway", "dns")})

    @r.post("/hostname")
    async def set_hostname(body: dict[str, Any] = Body(...)):
        return await helper("hostname", name=str(body.get("hostname", "")))

    @r.get("/timezones")
    async def timezones():
        return await helper("timezones")

    @r.post("/timezone")
    async def set_timezone(body: dict[str, Any] = Body(...)):
        return await helper("timezone", tz=str(body.get("timezone", "")))

    @r.post("/ssh")
    async def ssh(body: dict[str, Any] = Body(...)):
        return await helper("ssh", enabled=bool(body.get("enabled")), public_key=str(body.get("public_key") or ""))

    @r.post("/power")
    async def power(body: dict[str, Any] = Body(...)):
        action = body.get("action")
        if action not in ("reboot", "shutdown", "restart"):
            raise HTTPException(422, "action must be reboot, shutdown or restart")
        return await helper("power", action=action)

    @r.post("/os-upgrade")
    async def os_upgrade():
        return await helper("os-upgrade")

    @r.get("/logs")
    async def logs(lines: int = 300):
        lines = max(10, min(int(lines), 2000))
        if not shutil.which("journalctl"):
            return {"lines": [f"{e.get('level', 'info')}: {e.get('message')}" for e in ctl.bus.history if e.get("type") == "log"]}
        proc = await asyncio.create_subprocess_exec(
            "journalctl", "-u", "marquee", "-n", str(lines), "--no-pager", "-o", "short-iso",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await proc.communicate()
        return {"lines": out.decode(errors="replace").splitlines()}

    # -- backup / restore -----------------------------------------------------
    @r.get("/backup")
    async def backup():
        blob = make_backup(ctl)
        name = f"marquee-backup-{platform.node()}-{time.strftime('%Y%m%d-%H%M')}.tar.gz"
        return Response(blob, media_type="application/gzip",
                        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})

    @r.post("/restore")
    async def restore(request: Request):
        blob = await request.body()
        if len(blob) > 20 * 1024 * 1024:
            raise HTTPException(413, "backup too large")
        return await restore_backup(ctl, blob)

    # -- access token -----------------------------------------------------------
    @r.post("/token")
    async def set_token(body: dict[str, Any] = Body(...)):
        """Set or change the API token (stored as a secret). Requires the current token if one is set."""
        if not ctl.store:
            raise HTTPException(409, "no config store")
        token = str(body.get("token") or "").strip()
        if body.get("generate"):
            token = pysecrets.token_urlsafe(24)
        if token and len(token) < 12:
            raise HTTPException(422, "token must be at least 12 characters")
        if token:
            ctl.store.secrets.set("MARQUEE_API_TOKEN", token)
        else:
            ctl.store.secrets.delete("MARQUEE_API_TOKEN")
        await ctl.reload()
        return {"ok": True, "token": token or None}

    return r
