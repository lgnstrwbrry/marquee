"""Work out which device an activity's remote should drive when its controls aren't set.

An activity built in Settings often leaves Volume / Play-pause / Navigation empty, which used
to leave the Remote tab with nothing to show. Marquee knows which devices the activity turns on
and what each can do, so it fills the gaps:

* navigation / transport: the best *source* (a device without inputs: Apple TV, Zidoo, a disc
  player) - touchpad or Now Playing beats transport beats navigation. A display or receiver is
  used only when the activity has no source (e.g. "LG TV apps").
* volume: a receiver if the activity uses one, otherwise any device with volume (the TV).

Explicit settings always win; only empty fields are filled.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from .config import Activity, Controls

RECEIVER_TYPES = {"integra", "onkyo", "denon", "marantz", "yamaha", "anthem", "nad"}


def _caps(d: Any) -> set[str]:
    return set(getattr(d, "capabilities", None) or (d.get("capabilities", []) if isinstance(d, dict) else []))


def _type(d: Any) -> str:
    return getattr(d, "type_name", None) or (d.get("type", "") if isinstance(d, dict) else "")


def source_rank(d: Any) -> int:
    caps = _caps(d)
    if not caps & {"navigation", "transport", "touchpad", "now_playing"}:
        return 0
    skill = 3 if caps & {"touchpad", "now_playing"} else 2 if "transport" in caps else 1
    return skill + (10 if "input" not in caps else 0)  # sources (no inputs) before displays


def volume_rank(d: Any) -> int:
    if "volume" not in _caps(d):
        return 0
    return 2 if _type(d) in RECEIVER_TYPES else 1


def _best(ids: Iterable[str], devices: Mapping[str, Any], rank) -> str | None:
    best, best_rank = None, 0
    for i in ids:  # first in activity order wins ties
        r = rank(devices[i]) if i in devices else 0
        if r > best_rank:
            best, best_rank = i, r
    return best


def effective_controls(act: Activity, devices: Mapping[str, Any]) -> Controls:
    c = act.controls
    ids = act.devices()
    src = _best(ids, devices, source_rank)
    return Controls(
        navigation=c.navigation or c.transport or src,
        transport=c.transport or c.navigation or src,
        volume=c.volume or _best(ids, devices, volume_rank),
    )
