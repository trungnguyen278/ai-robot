# SPDX-License-Identifier: MIT
"""Configuration: ``base.toml``, then a profile, then an optional local file.

A configuration directory holds ``base.toml`` (shared by all profiles),
``profiles/<name>.toml`` (one per way of running the robot) and an optional,
git-ignored ``local.toml`` (settings for one machine). They are merged in that order.
"""

from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

CONFIG_DIR_ENV = "AI_ROBOT_CONFIG_DIR"
PROTOCOL_DIR_ENV = "AI_ROBOT_PROTOCOL_DIR"
PLATFORM_DIR_ENV = "AI_ROBOT_PLATFORM_DIR"

# Lists that each file adds to, rather than replaces: the modules that a profile, or one
# machine, leaves out (``join``).
JOINED = (("modules", "disabled"),)


class ConfigError(Exception):
    """The configuration is missing, malformed or inconsistent."""


def default_config_dir() -> Path:
    """``$AI_ROBOT_CONFIG_DIR`` if set, otherwise the ``config`` folder of this checkout."""
    if value := os.environ.get(CONFIG_DIR_ENV):
        return Path(value)
    # src/ai_robot/core/config.py -> software/config
    return Path(__file__).resolve().parents[3] / "config"


def protocol_dir() -> Path:
    """``$AI_ROBOT_PROTOCOL_DIR`` if set, otherwise the ``protocol`` folder of this
    checkout: the protocols inside the robot, such as the screen's, and the copy of the
    cloud link that it still speaks."""
    if value := os.environ.get(PROTOCOL_DIR_ENV):
        return Path(value)
    # src/ai_robot/core/config.py -> protocol
    return Path(__file__).resolve().parents[4] / "protocol"


def platform_dir() -> Path:
    """``$AI_ROBOT_PLATFORM_DIR`` if set, otherwise the ``platform/protocols`` folder of
    this checkout: the protocols the robot shares with the project's other repositories,
    from ai-platform, which this repository pins at ``platform/``."""
    if value := os.environ.get(PLATFORM_DIR_ENV):
        return Path(value)
    # src/ai_robot/core/config.py -> platform/protocols
    return Path(__file__).resolve().parents[4] / "platform" / "protocols"


def available_profiles(config_dir: Path) -> list[str]:
    """Names of the profiles in ``config_dir``."""
    return sorted(path.stem for path in (config_dir / "profiles").glob("*.toml"))


def load_config(profile: str, config_dir: Path | None = None) -> dict[str, Any]:
    """Load ``base.toml`` and merge ``profiles/<profile>.toml`` and ``local.toml`` on top
    (``merge``)."""
    config_dir = default_config_dir() if config_dir is None else config_dir
    base = config_dir / "base.toml"
    if not base.is_file():
        raise ConfigError(f"{base} not found (use --config-dir or {CONFIG_DIR_ENV})")
    profile_file = config_dir / "profiles" / f"{profile}.toml"
    if not profile_file.is_file():
        available = ", ".join(available_profiles(config_dir)) or "none"
        raise ConfigError(f"unknown profile {profile!r} (available: {available})")
    layers = [_read(base), _read(profile_file)]
    local = config_dir / "local.toml"
    if local.is_file():
        layers.append(_read(local))
    return merge(layers)


def merge(layers: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """``layers``, each merged over the ones before it (``deep_merge``), but for the
    lists of ``JOINED``, which each layer adds to (``join``)."""
    config: dict[str, Any] = {}
    for layer in layers:
        merged = deep_merge(config, layer)
        for path in JOINED:
            added = _at(layer, path)
            if isinstance(added, list):
                before = _at(config, path)
                merged = _with(
                    merged, path, join(before if isinstance(before, list) else [], added)
                )
        config = merged
    return config


def join(before: Sequence[Any], added: Sequence[Any]) -> list[Any]:
    """The items of ``before``, then those of ``added`` that it lacks, in order; an
    empty string in ``added`` drops every item before it. Cargo joins the arrays of its
    configuration files so (The Cargo Book, Configuration, Hierarchical structure), and
    systemd and git reset a list when the empty string is assigned to it
    (systemd.unit(5); gitcredentials(7), credential.helper), all read 2026-12-04."""
    joined = list(before)
    for item in added:
        if item == "":
            joined = []
        elif item not in joined:
            joined.append(item)
    return joined


def _at(table: Mapping[str, Any], path: Sequence[str]) -> Any:
    """The value at ``path`` in ``table``, or ``None`` if there is none."""
    value: Any = table
    for key in path:
        if not isinstance(value, Mapping):
            return None
        value = value.get(key)
    return value


def _with(table: Mapping[str, Any], path: Sequence[str], value: Any) -> dict[str, Any]:
    """A copy of ``table`` whose value at ``path``, whose tables exist, is ``value``."""
    head, *rest = path
    copy = dict(table)
    copy[head] = _with(table[head], rest, value) if rest else value
    return copy


def get_table(parent: Mapping[str, Any], key: str, where: str | None = None) -> Mapping[str, Any]:
    """The table ``parent[key]``, or an empty one if it is missing.

    ``where`` names the table in error messages; it defaults to ``key``.
    """
    value = parent.get(key, {})
    if not isinstance(value, Mapping):
        raise ConfigError(f"[{where or key}] must be a table")
    return value


def deep_merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """Return ``base`` updated with ``override``.

    Tables present in both are merged key by key; any other value, lists included, is
    replaced. Neither argument is modified.
    """
    merged = dict(base)
    for key, value in override.items():
        current = merged.get(key)
        if isinstance(current, Mapping) and isinstance(value, Mapping):
            merged[key] = deep_merge(current, value)
        else:
            merged[key] = value
    return merged


def _read(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as file:
            return tomllib.load(file)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise ConfigError(f"{path}: {error}") from None
