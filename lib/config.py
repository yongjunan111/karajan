"""Configuration loading for orchctl.

Config file: <state-root>/config.yaml
Example:     <state-root>/config.example.yaml

Missing config file is not an error — all values have sensible defaults.
Set KARAJAN_STATE_ROOT to keep live state outside the product repo.
"""
import os
import yaml

from . import storage


CONFIG_PATH = os.path.join(storage.ORCHESTRATOR_DIR, "config.yaml")


class ConfigError(Exception):
    pass


CONFIG_EXAMPLE_PATH = os.path.join(storage.ORCHESTRATOR_DIR, "config.example.yaml")

_DEFAULTS = {
    "worker": {
        "permissions_mode": "normal",  # normal | skip-permissions
        "claude_bin": "claude",
    },
    "dispatch": {
        "auto_launch_worker": True,
        "auto_register_peer": True,
    },
    "wiki": {
        "auto_suggest": True,
    },
}


def load_config(path=None) -> dict:
    """Load config from the active state root, merged with defaults.

    Returns defaults if the file does not exist or is empty.
    Raises ConfigError if the file exists but is malformed or not a mapping.
    """
    config_path = CONFIG_PATH if path is None else os.fspath(path)
    config = _deep_copy_defaults()
    if os.path.exists(config_path):
        try:
            with open(config_path, "r") as f:
                raw = yaml.safe_load(f)
        except (yaml.YAMLError, OSError) as e:
            raise ConfigError(f"Cannot read config {config_path}: {e}") from e
        if raw is None:
            return config
        if not isinstance(raw, dict):
            raise ConfigError(f"{config_path} must be a YAML mapping, got {type(raw).__name__}")
        _deep_merge(config, raw)
    validate_config(config)
    return config


def validate_config(config: dict) -> None:
    """Validate known settings without rejecting future extension keys."""
    if not isinstance(config, dict):
        raise ConfigError("Config must be a mapping")
    for section in ("worker", "dispatch", "wiki"):
        if not isinstance(config.get(section, {}), dict):
            raise ConfigError(f"{section} must be a mapping")
    for section, key in (("dispatch", "auto_launch_worker"),
                         ("dispatch", "auto_register_peer"),
                         ("wiki", "auto_suggest")):
        if key in config.get(section, {}) and type(config[section][key]) is not bool:
            raise ConfigError(f"{section}.{key} must be true or false (unquoted)")
    worker = config.get("worker", {})
    if worker.get("permissions_mode", "normal") not in ("normal", "auto", "skip-permissions"):
        raise ConfigError("worker.permissions_mode must be normal, auto, or skip-permissions")
    for key in ("claude_bin", "model"):
        if key in worker and (not isinstance(worker[key], str) or not worker[key].strip()):
            raise ConfigError(f"worker.{key} must be a non-empty string")


def _deep_copy_defaults() -> dict:
    """Return a fresh deep copy of defaults."""
    import copy
    return copy.deepcopy(_DEFAULTS)


def _deep_merge(base: dict, override: dict) -> None:
    """Merge override into base in place. Nested dicts are merged recursively."""
    for key, value in override.items():
        if key in base and isinstance(base[key], dict) and isinstance(value, dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value
