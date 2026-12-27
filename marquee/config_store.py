"""Editable configuration: comment-preserving YAML edits, validation, backups and secrets.

Every change follows the same path:
  1. load the YAML *without* expanding ``${VAR}`` references (so secrets stay out)
  2. apply the edit to the round-trip document (ruamel keeps comments and order)
  3. validate the whole result with the normal config models
  4. back up the current file, write the new one atomically, and return its version

A ``version`` (hash of the file) guards against two people editing at once.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.constructor import DuplicateKeyError
from ruamel.yaml.error import YAMLError
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.scalarstring import DoubleQuotedScalarString

from .config import AppConfig, ConfigError, parse_config

SECRET_KEYS = re.compile(r"(password|passwd|secret|token|client_key|credentials|creds|app_key|api_key)$", re.I)
ENV_REF = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-[^}]*)?\}$")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_\-]{0,47}$")
MAX_BACKUPS = 30


class VersionConflict(ConfigError):
    pass


class SecretStore:
    """Secrets entered in the UI. Stored outside the config file with 0600 permissions.
    Values are never returned by the API."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _read(self) -> dict[str, str]:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}

    def values(self) -> dict[str, str]:
        return self._read()

    def names(self) -> list[str]:
        return sorted(self._read())

    def set(self, name: str, value: str) -> None:
        if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", name):
            raise ConfigError("secret names must be UPPER_SNAKE_CASE")
        data = self._read()
        data[name] = value
        self._write(data)

    def delete(self, name: str) -> None:
        data = self._read()
        data.pop(name, None)
        self._write(data)

    def _write(self, data: dict[str, str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=1, sort_keys=True)
        os.replace(tmp, self.path)


def _yaml() -> YAML:
    y = YAML()
    y.preserve_quotes = True
    y.indent(mapping=2, sequence=4, offset=2)
    y.width = 140
    return y


def _load(text: str) -> Any:
    """Parse for editing, with problems in plain words. A repeated key is worth its own message:
    Marquee itself starts (the last one wins), but the file can't be edited safely."""
    try:
        return _yaml().load(text)
    except DuplicateKeyError as e:
        m = re.search(r'duplicate key "([^"]*)"', str(e.problem or ""))
        line = f" (line {e.problem_mark.line + 1})" if e.problem_mark else ""
        raise ConfigError(f"config.yaml has '{m.group(1) if m else 'a key'}' twice in the same section{line}. "
                          "Delete one of them, then save the file.") from e
    except YAMLError as e:
        raise ConfigError(f"YAML syntax error: {e}") from e


def to_plain(node: Any) -> Any:
    if isinstance(node, dict):
        return {str(k): to_plain(v) for k, v in node.items()}
    if isinstance(node, (list, tuple)):
        return [to_plain(v) for v in node]
    return node


def _flow(d: dict) -> CommentedMap:
    m = CommentedMap(d)
    m.fa.set_flow_style()
    return m


_AMBIGUOUS = re.compile(r"^(y|n|yes|no|on|off|true|false|null|~)$", re.I)


def _quote_ambiguous(obj: Any) -> Any:
    """The loader is YAML 1.1 (PyYAML), where a bare ``on`` means True. Quote such
    strings so ``equals: "on"`` stays a string after a UI edit."""
    if isinstance(obj, dict):
        return {k: _quote_ambiguous(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_quote_ambiguous(v) for v in obj]
    if isinstance(obj, str) and _AMBIGUOUS.match(obj):
        return DoubleQuotedScalarString(obj)
    return obj


def _merge(old: Any, new: Any) -> Any:
    """Apply ``new`` (plain data) onto ``old`` (round-trip node) in place where the
    shapes match, so unchanged lines keep their comments, quoting and style."""
    if isinstance(old, dict) and isinstance(new, dict):
        for k in [k for k in old if k not in new]:
            del old[k]
        for k, v in new.items():
            old[k] = _merge(old[k], v) if k in old else v
        return old
    if isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
        for i, v in enumerate(new):
            old[i] = _merge(old[i], v)
        return old
    if not isinstance(old, (dict, list)) and not isinstance(new, (dict, list)) and old == new:
        return old  # keep the original scalar (quote style)
    return new


def _style_step(step: dict) -> Any:
    """Keep steps compact (``{device: avr, command: power_on}``) like hand-written config."""
    if "wait_for" in step and isinstance(step["wait_for"], dict):
        out = CommentedMap(wait_for=_flow(step["wait_for"]))
        out.update((k, v) for k, v in step.items() if k != "wait_for")
        return out
    if "parallel" in step:
        m = CommentedMap((k, v) for k, v in step.items() if k != "parallel")
        seq = CommentedSeq(_style_step(s) for s in step["parallel"])
        out = CommentedMap(parallel=seq)
        out.update(m)
        return out
    clean = {k: (_flow(v) if isinstance(v, dict) else v) for k, v in step.items()}
    return _flow(clean) if len(json.dumps(step)) < 110 else CommentedMap(clean)


def _style_activity(act: dict) -> CommentedMap:
    m = CommentedMap()
    for k, v in act.items():
        if k in ("start", "stop") and isinstance(v, list):
            m[k] = CommentedSeq(_style_step(s) for s in v)
        elif k == "controls" and isinstance(v, dict):
            m[k] = _flow(v)
        elif k == "buttons" and isinstance(v, list):
            m[k] = CommentedSeq(_flow(b) for b in v)
        else:
            m[k] = v
    return m


def _style_device(dev: dict) -> CommentedMap:
    m = CommentedMap()
    for k, v in dev.items():
        m[k] = _flow(v) if isinstance(v, dict) and k in ("inputs", "hdmi_outputs") else v
    return m


def _clean(d: dict) -> dict:
    """Drop empty optional values so the YAML stays tidy."""
    out = {}
    for k, v in d.items():
        if v is None or v == "" or v == {} or v == []:
            continue
        out[k] = v
    return out


class ConfigStore:
    def __init__(self, path: str | Path, data_dir: str | Path) -> None:
        self.path = Path(path)
        self.data_dir = Path(data_dir)
        self.secrets = SecretStore(self.data_dir / "secrets.json")
        self.backup_dir = self.data_dir / "config-backups"

    # -- reading ---------------------------------------------------------------

    def text(self) -> str:
        return self.path.read_text(encoding="utf-8")

    @staticmethod
    def version_of(text: str) -> str:
        return hashlib.sha256(text.encode()).hexdigest()[:16]

    def version(self) -> str:
        return self.version_of(self.text())

    def env(self) -> dict[str, str]:
        # Secrets saved from the UI win over the process environment.
        return {**os.environ, **self.secrets.values()}

    def load(self) -> AppConfig:
        return parse_config(self.text(), self.env())

    def doc(self, text: str | None = None) -> CommentedMap:
        doc = _load(text if text is not None else self.text()) or CommentedMap()
        doc.setdefault("devices", CommentedSeq())
        doc.setdefault("activities", CommentedSeq())
        return doc

    def snapshot(self) -> dict[str, Any]:
        text = self.text()
        doc = to_plain(self.doc(text))
        names = set(self.secrets.names())
        refs = sorted(set(re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)", text)))
        return {
            "version": self.version_of(text),
            "server": doc.get("server", {}),
            "devices": doc.get("devices", []),
            "activities": doc.get("activities", []),
            "rooms": doc.get("rooms", []),
            "secrets": [
                {"name": n, "stored": n in names, "env": n in os.environ}
                for n in sorted(names | set(refs))
            ],
        }

    # -- writing ---------------------------------------------------------------

    def _dump(self, doc: CommentedMap) -> str:
        buf = io.StringIO()
        _yaml().dump(doc, buf)
        return buf.getvalue()

    def _commit(self, new_text: str, expected_version: str | None) -> str:
        current = self.text()
        if expected_version and expected_version != self.version_of(current):
            raise VersionConflict("the config changed since you opened it; reload and try again")
        parse_config(new_text, self.env())  # raises ConfigError with details
        self._backup(current)
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        tmp.write_text(new_text, encoding="utf-8")
        try:
            os.chmod(tmp, os.stat(self.path).st_mode & 0o777)
        except OSError:
            pass
        os.replace(tmp, self.path)
        return self.version_of(new_text)

    def _backup(self, text: str) -> None:
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        name = self.backup_dir / f"config-{stamp}.yaml"
        n = 1
        while name.exists():
            name = self.backup_dir / f"config-{stamp}-{n}.yaml"
            n += 1
        name.write_text(text, encoding="utf-8")
        for old in sorted(self.backup_dir.glob("config-*.yaml"))[:-MAX_BACKUPS]:
            old.unlink(missing_ok=True)

    def backups(self) -> list[dict[str, Any]]:
        if not self.backup_dir.is_dir():
            return []
        return [
            {"name": p.name, "size": p.stat().st_size, "modified": p.stat().st_mtime}
            for p in sorted(self.backup_dir.glob("config-*.yaml"), reverse=True)
        ]

    def restore(self, name: str, version: str | None) -> str:
        p = (self.backup_dir / name).resolve()
        if p.parent != self.backup_dir.resolve() or not p.is_file():
            raise ConfigError(f"no backup named {name}")
        return self._commit(p.read_text(encoding="utf-8"), version)

    def put_raw(self, text: str, version: str | None) -> str:
        _load(text)
        return self._commit(text, version)

    # -- secrets ---------------------------------------------------------------

    def _extract_secrets(self, owner: str, obj: dict[str, Any], secret_keys: set[str]) -> dict[str, Any]:
        """Move literal secret values out of a device dict into the secret store."""
        out = dict(obj)
        for k, v in obj.items():
            is_secret = k in secret_keys or SECRET_KEYS.search(k)
            if isinstance(v, str) and v and is_secret and not ENV_REF.match(v):
                name = re.sub(r"[^A-Z0-9_]", "_", f"{owner}_{k}".upper())
                self.secrets.set(name, v)
                out[k] = "${" + name + "}"
        return out

    # -- devices -----------------------------------------------------------------

    def upsert_device(self, dev: dict[str, Any], original_id: str | None, version: str | None,
                      secret_keys: set[str] | None = None) -> str:
        dev = _clean(dict(dev))
        new_id = str(dev.get("id", ""))
        if not ID_RE.match(new_id):
            raise ConfigError("device id must be lowercase letters, digits, - or _ (max 48)")
        if not dev.get("type"):
            raise ConfigError("device type is required")
        dev = _quote_ambiguous(self._extract_secrets(new_id, dev, secret_keys or set()))
        doc = self.doc()
        devices = doc["devices"]
        idx = next((i for i, d in enumerate(devices) if d.get("id") == (original_id or new_id)), None)
        if original_id is None and idx is not None:
            raise ConfigError(f"a device with id '{new_id}' already exists")
        if original_id and new_id != original_id and any(d.get("id") == new_id for d in devices):
            raise ConfigError(f"a device with id '{new_id}' already exists")
        # Put id/name/type first for readability.
        ordered = {k: dev[k] for k in ("id", "name", "type", "icon") if k in dev}
        ordered.update({k: v for k, v in dev.items() if k not in ordered})
        styled = _style_device(ordered)
        if idx is None:
            if original_id:
                raise ConfigError(f"no device '{original_id}'")
            devices.append(styled)
        else:
            devices[idx] = _merge(devices[idx], styled)
        if original_id and new_id != original_id:
            for act in doc["activities"]:
                _rename_refs(act, original_id, new_id)
        return self._commit(self._dump(doc), version)

    def delete_device(self, device_id: str, version: str | None) -> str:
        doc = self.doc()
        users = [a.get("name", a.get("id")) for a in doc["activities"] if device_id in _refs(to_plain(a))]
        if users:
            raise ConfigError(f"'{device_id}' is used by: {', '.join(users)}. Remove it from those activities first.")
        before = len(doc["devices"])
        doc["devices"] = CommentedSeq(d for d in doc["devices"] if d.get("id") != device_id)
        if len(doc["devices"]) == before:
            raise ConfigError(f"no device '{device_id}'")
        return self._commit(self._dump(doc), version)

    # -- activities ----------------------------------------------------------------

    def upsert_activity(self, act: dict[str, Any], original_id: str | None, version: str | None) -> str:
        act = _quote_ambiguous(_clean(dict(act)))
        new_id = str(act.get("id", ""))
        if not ID_RE.match(new_id):
            raise ConfigError("activity id must be lowercase letters, digits, - or _ (max 48)")
        doc = self.doc()
        acts = doc["activities"]
        idx = next((i for i, a in enumerate(acts) if a.get("id") == (original_id or new_id)), None)
        if original_id is None and idx is not None:
            raise ConfigError(f"an activity with id '{new_id}' already exists")
        if original_id and new_id != original_id and any(a.get("id") == new_id for a in acts):
            raise ConfigError(f"an activity with id '{new_id}' already exists")
        ordered = {k: act[k] for k in ("id", "name", "icon", "room", "description") if k in act}
        ordered.update({k: v for k, v in act.items() if k not in ordered})
        styled = _style_activity(ordered)
        if idx is None:
            if original_id:
                raise ConfigError(f"no activity '{original_id}'")
            acts.append(styled)
        else:
            acts[idx] = _merge(acts[idx], styled)
        return self._commit(self._dump(doc), version)

    def delete_activity(self, activity_id: str, version: str | None) -> str:
        doc = self.doc()
        before = len(doc["activities"])
        doc["activities"] = CommentedSeq(a for a in doc["activities"] if a.get("id") != activity_id)
        if len(doc["activities"]) == before:
            raise ConfigError(f"no activity '{activity_id}'")
        return self._commit(self._dump(doc), version)

    def set_room_icon(self, name: str, icon: str | None, version: str | None) -> str:
        """Give a room an icon (None: back to the default). Keeps the rooms section tidy."""
        name = name.strip()
        if not name:
            raise ConfigError("room name is empty")
        doc = self.doc()
        rooms = doc.get("rooms")
        if rooms is None:
            rooms = doc["rooms"] = CommentedSeq()
        entry = next((r for r in rooms if str(r.get("name", "")).strip() == name), None)
        if icon:
            if entry is None:
                rooms.append(_flow({"name": name, "icon": icon}))
            else:
                entry["icon"] = icon
        elif entry is not None:
            entry.pop("icon", None)
            if set(entry) == {"name"}:
                rooms.remove(entry)
        if not rooms:
            del doc["rooms"]
        return self._commit(self._dump(doc), version)

    def set_theme(self, theme: str, version: str | None) -> str:
        return self._set_look("theme", theme, version)

    def set_style(self, style: str, version: str | None) -> str:
        return self._set_look("style", style, version)

    def _set_look(self, key: str, value: str, version: str | None) -> str:
        doc = self.doc()
        server = doc.get("server")
        if server is None:
            server = doc["server"] = CommentedMap()
        if value == "marquee":
            server.pop(key, None)
        else:
            server[key] = value
        return self._commit(self._dump(doc), version)

    def reorder(self, section: str, ids: list[str], version: str | None) -> str:
        if section not in ("devices", "activities"):
            raise ConfigError("can only reorder devices or activities")
        doc = self.doc()
        items = {i.get("id"): i for i in doc[section]}
        if set(ids) != set(items):
            raise ConfigError("reorder list must contain every id exactly once")
        doc[section] = CommentedSeq(items[i] for i in ids)
        return self._commit(self._dump(doc), version)


def _refs(act: dict[str, Any]) -> set[str]:
    out: set[str] = set(act.get("uses") or [])

    def walk(steps):
        for s in steps or []:
            for k in ("device",):
                if s.get(k):
                    out.add(s[k])
            for k in ("wait_for", "when"):
                if isinstance(s.get(k), dict) and s[k].get("device"):
                    out.add(s[k]["device"])
            walk(s.get("parallel"))

    walk(act.get("start"))
    walk(act.get("stop"))
    out.update(v for v in (act.get("controls") or {}).values() if v)
    out.update(b.get("device") for b in act.get("buttons") or [] if b.get("device"))
    return out


def _rename_refs(act: Any, old: str, new: str) -> None:
    def walk(steps):
        for s in steps or []:
            if s.get("device") == old:
                s["device"] = new
            for k in ("wait_for", "when"):
                if isinstance(s.get(k), dict) and s[k].get("device") == old:
                    s[k]["device"] = new
            walk(s.get("parallel"))

    walk(act.get("start"))
    walk(act.get("stop"))
    if act.get("uses"):
        act["uses"] = CommentedSeq(new if u == old else u for u in act["uses"])
    for k, v in list((act.get("controls") or {}).items()):
        if v == old:
            act["controls"][k] = new
    for b in act.get("buttons") or []:
        if b.get("device") == old:
            b["device"] = new
