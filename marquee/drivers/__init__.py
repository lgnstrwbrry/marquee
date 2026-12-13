"""Driver registry.

Built-in drivers are imported lazily, so optional dependencies (pyatv, broadlink)
are only needed when a device of that type is configured.

Third-party drivers can be added two ways:
  * a Python package exposing an entry point in the ``marquee.drivers`` group
  * a ``.py`` file dropped into the plugins directory (``MARQUEE_PLUGIN_DIR``,
    default ``<data_dir>/plugins``) defining one or more ``Driver`` subclasses
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import sys
from importlib.metadata import entry_points
from pathlib import Path

from .base import Driver, DriverError, UnsupportedCommand

log = logging.getLogger(__name__)

BUILTIN: dict[str, str] = {
    "pjlink": "marquee.drivers.pjlink:PJLinkDriver",
    "denon": "marquee.drivers.denon:DenonDriver",
    "marantz": "marquee.drivers.denon:DenonDriver",
    "integra": "marquee.drivers.integra:IntegraDriver",
    "onkyo": "marquee.drivers.integra:IntegraDriver",
    "pioneer": "marquee.drivers.integra:IntegraDriver",
    "jvc": "marquee.drivers.jvc:JVCDriver",
    "webos": "marquee.drivers.webos:WebOSDriver",
    "lg": "marquee.drivers.webos:WebOSDriver",
    "zidoo": "marquee.drivers.zidoo:ZidooDriver",
    "panasonic_bd": "marquee.drivers.panasonic_bd:PanasonicBDDriver",
    "epson": "marquee.drivers.projectors:EpsonDriver",
    "sony_projector": "marquee.drivers.projectors:SonyProjectorDriver",
    "benq": "marquee.drivers.projectors:BenQDriver",
    "optoma": "marquee.drivers.projectors:OptomaDriver",
    "yamaha": "marquee.drivers.receivers:YamahaDriver",
    "anthem": "marquee.drivers.receivers:AnthemDriver",
    "nad": "marquee.drivers.receivers:NADDriver",
    "samsung": "marquee.drivers.tvs:SamsungTVDriver",
    "sony_bravia": "marquee.drivers.tvs:BraviaDriver",
    "oppo": "marquee.drivers.players:OppoDriver",
    "kodi": "marquee.drivers.players:KodiDriver",
    "androidtv": "marquee.drivers.players:AndroidTVDriver",
    "firetv": "marquee.drivers.players:FireTVDriver",
    "roku": "marquee.drivers.roku:RokuDriver",
    "sonos": "marquee.drivers.sonos:SonosDriver",
    "appletv": "marquee.drivers.appletv:AppleTVDriver",
    "hue": "marquee.drivers.hue:HueDriver",
    "govee": "marquee.drivers.govee:GoveeDriver",
    "broadlink_ir": "marquee.drivers.ir:BroadlinkIRDriver",
    "globalcache_ir": "marquee.drivers.ir:GlobalCacheIRDriver",
    "generic_tcp": "marquee.drivers.generic:GenericTCPDriver",
    "generic_http": "marquee.drivers.generic:GenericHTTPDriver",
    "bluetooth": "marquee.drivers.bluetooth:BluetoothDriver",
    "mock": "marquee.drivers.mock:MockDriver",
}

_extra: dict[str, type[Driver]] = {}


def register(cls: type[Driver]) -> type[Driver]:
    """Register a driver class (usable as a decorator in plugin files)."""
    if not cls.type_name:
        raise ValueError(f"{cls.__name__} needs a type_name")
    _extra[cls.type_name] = cls
    return cls


def load_plugins(plugin_dir: str | Path | None) -> None:
    try:
        for ep in entry_points(group="marquee.drivers"):
            try:
                register(ep.load())
            except Exception:
                log.exception("failed to load driver entry point %s", ep.name)
    except Exception:  # pragma: no cover
        pass
    if not plugin_dir:
        return
    p = Path(plugin_dir)
    if not p.is_dir():
        return
    for f in sorted(p.glob("*.py")):
        name = f"marquee_plugin_{f.stem}"
        try:
            spec = importlib.util.spec_from_file_location(name, f)
            mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
            sys.modules[name] = mod
            spec.loader.exec_module(mod)  # type: ignore[union-attr]
            for obj in vars(mod).values():
                if isinstance(obj, type) and issubclass(obj, Driver) and obj is not Driver and obj.type_name:
                    register(obj)
            log.info("loaded driver plugin %s", f.name)
        except Exception:
            log.exception("failed to load driver plugin %s", f)


def get_driver_class(type_name: str) -> type[Driver]:
    if type_name in _extra:
        return _extra[type_name]
    target = BUILTIN.get(type_name)
    if not target:
        raise DriverError(f"unknown device type '{type_name}' (known: {', '.join(sorted(available()))})")
    mod_name, cls_name = target.split(":")
    return getattr(importlib.import_module(mod_name), cls_name)


def available() -> list[str]:
    return sorted(set(BUILTIN) | set(_extra))


__all__ = ["Driver", "DriverError", "UnsupportedCommand", "get_driver_class", "available", "register", "load_plugins"]
