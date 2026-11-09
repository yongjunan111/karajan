"""Invalid operator settings must never turn on runtime actions by truthiness."""

from pathlib import Path
import sys

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib import config


@pytest.mark.parametrize(
    "raw",
    [
        {"dispatch": {"auto_register_peer": "false"}},
        {"dispatch": {"auto_launch_worker": "true"}},
        {"dispatch": {"auto_launch_worker": 1}},
        {"wiki": {"auto_suggest": None}},
        {"worker": "claude"},
        {"dispatch": []},
        {"worker": {"permissions_mode": "skip"}},
        {"worker": {"claude_bin": []}},
        {"worker": {"claude_bin": ""}},
        {"worker": {"model": 12}},
    ],
)
def test_invalid_settings_fail_closed(tmp_path, monkeypatch, raw):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(raw))
    monkeypatch.setattr(config, "CONFIG_PATH", str(path))
    with pytest.raises(config.ConfigError):
        config.load_config()


def test_explicit_config_path_and_real_false_are_supported(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("dispatch:\n  auto_launch_worker: false\nworker:\n  permissions_mode: auto\n")
    loaded = config.load_config(path=str(path))
    assert loaded["dispatch"]["auto_launch_worker"] is False
    assert loaded["worker"]["permissions_mode"] == "auto"
    assert loaded["dispatch"]["auto_register_peer"] is True
