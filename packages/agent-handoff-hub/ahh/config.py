"""Configuration loading and validation for AHH.

Thresholds are policy defaults (65 / 75 / 85 %), not measured degradation points.
Per-model overrides exist because a 1M-window model and a 200k-window model do not
carry the same absolute content at the same ratio.
"""

from __future__ import annotations

import json
import os

DEFAULT_CONFIG = {
    "version": 1,
    "handoff": {"root": ".handoff", "keep_history": 5},
    "thresholds": {"warn": 0.65, "handoff": 0.75, "protect": 0.85},
    "latch": {"reset_below": 0.55},
    "windows": {"default": None, "by_model": {}},
    "models": {},
    "redaction": {"enabled": True},
    # How a host should invoke this CLI. Printed inside hook reminders so the
    # model runs a command that actually exists in that install.
    "cli": "python -m ahh",
}

CONFIG_NAME = "ahh.config.json"


class ConfigError(ValueError):
    pass


def _merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def _check_thresholds(th: dict, where: str, reset_below: float | None = None) -> None:
    try:
        warn = float(th["warn"])
        handoff = float(th["handoff"])
        protect = float(th["protect"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ConfigError("%s: thresholds need numeric warn/handoff/protect (%s)" % (where, exc))
    for name, value in (("warn", warn), ("handoff", handoff), ("protect", protect)):
        if not 0 < value <= 1.0:
            raise ConfigError("%s: threshold %s must be in (0, 1], got %r" % (where, name, value))
    if not (warn < handoff <= protect):
        raise ConfigError("%s: require warn < handoff <= protect, got %s/%s/%s" % (where, warn, handoff, protect))
    if reset_below is not None and not (0 <= float(reset_below) < warn):
        raise ConfigError("%s: latch.reset_below must be >= 0 and < warn" % where)


class Config:
    def __init__(self, data: dict, path: str | None = None):
        self.data = data
        self.path = path

    # --- accessors -----------------------------------------------------
    @property
    def handoff_root_name(self) -> str:
        return self.data["handoff"]["root"]

    @property
    def keep_history(self) -> int:
        return int(self.data["handoff"]["keep_history"])

    @property
    def reset_below(self) -> float:
        return float(self.data["latch"]["reset_below"])

    @property
    def cli_command(self) -> str:
        return str(self.data.get("cli") or "python -m ahh")

    def thresholds_for(self, model: str | None) -> dict:
        base = dict(self.data["thresholds"])
        if model:
            override = (self.data.get("models") or {}).get(model) or {}
            if "thresholds" in override:
                base.update(override["thresholds"])
        return {key: float(base[key]) for key in ("warn", "handoff", "protect")}

    def window_for(self, model: str | None) -> int | None:
        if model:
            override = (self.data.get("models") or {}).get(model) or {}
            if override.get("context_window"):
                return int(override["context_window"])
            by_model = (self.data.get("windows") or {}).get("by_model") or {}
            if model in by_model and by_model[model]:
                return int(by_model[model])
        default = (self.data.get("windows") or {}).get("default")
        return int(default) if default else None

    def validate(self) -> None:
        _check_thresholds(self.data["thresholds"], "config", self.data["latch"]["reset_below"])
        for model, override in (self.data.get("models") or {}).items():
            if override.get("context_window") is not None and int(override["context_window"]) <= 0:
                raise ConfigError("models.%s.context_window must be positive" % model)
            if "thresholds" in override:
                _check_thresholds(override["thresholds"], "models.%s" % model)
        if int(self.data["handoff"]["keep_history"]) < 0:
            raise ConfigError("handoff.keep_history must be >= 0")
        if not isinstance(self.data.get("cli"), str) or not self.data["cli"].strip():
            raise ConfigError("cli must be a non-empty string")


def config_paths(root: str) -> list[str]:
    return [
        os.path.join(root, ".handoff", CONFIG_NAME),
        os.path.join(root, CONFIG_NAME),
    ]


def load_config(root: str, explicit: str | None = None) -> Config:
    data = json.loads(json.dumps(DEFAULT_CONFIG))
    path = None
    candidates = [explicit] if explicit else config_paths(root)
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            try:
                with open(candidate, "r", encoding="utf-8") as handle:
                    override = json.load(handle)
            except (OSError, ValueError) as exc:
                raise ConfigError("cannot read config %s: %s" % (candidate, exc))
            if not isinstance(override, dict):
                raise ConfigError("config %s must be a JSON object" % candidate)
            data = _merge(data, override)
            path = candidate
            break
    config = Config(data, path)
    config.validate()
    return config
