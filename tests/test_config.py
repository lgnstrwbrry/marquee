import pytest

from marquee.config import ConfigError, parse_config, substitute_env

BASE = """
devices:
  - {id: a, type: mock}
  - {id: b, type: mock, host: "${B_HOST:-10.0.0.2}"}
activities:
  - id: x
    name: X
    start:
      - {device: a, command: power_on}
      - parallel:
          - {device: b, command: power_on}
          - {delay: 0.1}
      - wait_for: {device: a, key: power, equals: "on", timeout: 1}
"""


def test_parse_and_devices_order():
    cfg = parse_config(BASE, env={})
    act = cfg.activity("x")
    assert act.devices() == ["a", "b"]
    assert cfg.device("b").options["host"] == "10.0.0.2"


def test_env_substitution_and_missing():
    assert substitute_env("x=${FOO}", {"FOO": "1"}) == "x=1"
    assert substitute_env("# ${NOT_EXPANDED}\nx=1", {}) == "# ${NOT_EXPANDED}\nx=1"
    with pytest.raises(ConfigError, match="FOO"):
        substitute_env("x=${FOO}", {})


def test_unknown_device_reference():
    bad = BASE.replace("{device: b, command: power_on}", "{device: nope, command: power_on}")
    with pytest.raises(ConfigError, match="unknown device 'nope'"):
        parse_config(bad, env={})


def test_step_needs_exactly_one_kind():
    bad = BASE.replace("{delay: 0.1}", "{delay: 0.1, device: a, command: power_on}")
    with pytest.raises(ConfigError, match="exactly one"):
        parse_config(bad, env={})


def test_duplicate_ids():
    bad = BASE.replace("{id: b, type: mock,", "{id: a, type: mock,")
    with pytest.raises(ConfigError, match="duplicate device"):
        parse_config(bad, env={})
