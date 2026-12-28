"""One file describes one app: app.json. This module loads and checks it.

Everything specific to the app being watched lives in app.json: its name, its
health fields and rules, what must never be kept from its logs, how the AI
may see its health data, and its targets. The code reads it from here.

The file is checked once, when the program starts. A mistake stops startup
with a message that names the setting. Unknown keys are refused, so a typo
cannot silently turn a rule off. Nothing here has a default for a setting
that matters: the file must say it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping

TARGET_KEYS = {"host", "health_url", "namespace", "workload",
               "container_name", "restart_settle_seconds"}
SLUG_PATTERN = re.compile(r"[a-z][a-z0-9-]{0,30}[a-z0-9]|[a-z]")
PATH_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*")


class ConfigError(ValueError):
    """app.json is missing, unreadable, or breaks a rule. Says which setting."""


@dataclass(frozen=True)
class AppInfo:
    name: str
    slug: str
    description: str
    health_note: str
    conversation_prefixes: tuple[str, ...]

    @property
    def service_name(self) -> str:
        """The name this program reports itself as in traces and logs."""
        return f"{self.slug}-triage"


@dataclass(frozen=True)
class HealthRules:
    top_level_fields: tuple[str, ...]
    nested_fields: Mapping[str, tuple[str, ...]]
    model_visible_fields: tuple[str, ...]
    status_field: str
    status_ok: str
    must_be_true: tuple[str, ...]


@dataclass(frozen=True)
class AppConfig:
    app: AppInfo
    allowed_api_servers: tuple[str, ...]
    health: HealthRules
    targets: Mapping[str, Mapping[str, Any]]    # raw; targets.py validates each


def _object(value: Any, where: str, keys: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError(f"{where} must be an object")
    missing, extra = keys - set(value), set(value) - keys
    if missing:
        raise ConfigError(f"{where} is missing: {', '.join(sorted(missing))}")
    if extra:
        raise ConfigError(f"{where} has unknown settings: {', '.join(sorted(extra))}")
    return value


def _text(value: Any, where: str, *, empty_ok: bool = False) -> str:
    if not isinstance(value, str) or (not value.strip() and not empty_ok):
        raise ConfigError(f"{where} must be text" + ("" if empty_ok else " and not empty"))
    return value


def _text_list(value: Any, where: str, *, empty_ok: bool = False) -> tuple[str, ...]:
    if not isinstance(value, list) or (not value and not empty_ok):
        raise ConfigError(f"{where} must be a list" + ("" if empty_ok else " and not empty"))
    items = tuple(_text(item, f"{where} item") for item in value)
    if len(set(items)) != len(items):
        raise ConfigError(f"{where} has a repeated item")
    return items


def parse_app_config(raw: Any) -> AppConfig:
    """Check a loaded JSON object and turn it into an immutable AppConfig."""
    top = _object(raw, "the config", {"app", "cluster", "health", "targets"})

    app = _object(top["app"], "app", {"name", "slug", "description",
                                       "health_note", "conversation_prefixes"})
    slug = _text(app["slug"], "app.slug")
    if not SLUG_PATTERN.fullmatch(slug):
        raise ConfigError("app.slug must be lowercase letters, digits and "
                          "hyphens, starting with a letter")
    prefixes = _text_list(app["conversation_prefixes"],
                          "app.conversation_prefixes", empty_ok=True)
    for prefix in prefixes:
        # The classifier lower-cases the message, then matches the start.
        if prefix != prefix.lower() or prefix != prefix.lstrip():
            raise ConfigError("app.conversation_prefixes items must be lowercase "
                              "and not start with a space")
    info = AppInfo(name=_text(app["name"], "app.name"), slug=slug,
                   description=_text(app["description"], "app.description"),
                   health_note=_text(app["health_note"], "app.health_note",
                                     empty_ok=True),
                   conversation_prefixes=prefixes)

    cluster = _object(top["cluster"], "cluster", {"allowed_api_servers"})
    servers = _text_list(cluster["allowed_api_servers"],
                         "cluster.allowed_api_servers")
    if not all(s.startswith("https://") for s in servers):
        raise ConfigError("cluster.allowed_api_servers items must start with https://")

    h = _object(top["health"], "health",
                {"top_level_fields", "nested_fields", "model_visible_fields",
                 "status_field", "status_ok", "must_be_true"})
    top_fields = _text_list(h["top_level_fields"], "health.top_level_fields")
    nested_raw = h["nested_fields"]
    if not isinstance(nested_raw, dict):
        raise ConfigError("health.nested_fields must be an object")
    nested = {name: _text_list(keys, f"health.nested_fields.{name}")
              for name, keys in nested_raw.items()}
    known = set(top_fields) | set(nested)
    if set(top_fields) & set(nested):
        raise ConfigError("health.nested_fields repeats a top level field name")
    visible = _text_list(h["model_visible_fields"], "health.model_visible_fields",
                         empty_ok=True)
    if not set(visible) <= known:
        raise ConfigError("health.model_visible_fields names a field that is "
                          "not in health.top_level_fields or health.nested_fields")
    status_field = _text(h["status_field"], "health.status_field")
    if status_field not in top_fields:
        raise ConfigError("health.status_field must be in health.top_level_fields")
    must = _text_list(h["must_be_true"], "health.must_be_true", empty_ok=True)
    for path in must:
        section, _, key = path.partition(".")
        if not PATH_PATTERN.fullmatch(path) or key not in nested.get(section, ()):
            raise ConfigError("health.must_be_true items must be section.key, "
                              "listed in health.nested_fields")
    rules = HealthRules(
        top_level_fields=top_fields,
        nested_fields=MappingProxyType(nested),
        model_visible_fields=visible, status_field=status_field,
        status_ok=_text(h["status_ok"], "health.status_ok"), must_be_true=must)

    targets_raw = top["targets"]
    if not isinstance(targets_raw, dict) or not targets_raw:
        raise ConfigError("targets must be an object with at least one target")
    targets = {}
    for identifier, values in targets_raw.items():
        targets[identifier] = MappingProxyType(
            _object(values, f"targets.{identifier}", TARGET_KEYS))
    return AppConfig(app=info, allowed_api_servers=servers, health=rules,
                     targets=MappingProxyType(targets))


def load_app_config(path: Path) -> AppConfig:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"config file not found: {Path(path).name}") from None
    except (OSError, UnicodeDecodeError):
        raise ConfigError(f"config file could not be read: {Path(path).name}") from None
    except json.JSONDecodeError as exc:
        raise ConfigError(f"config file is not valid JSON: line {exc.lineno}, "
                          f"column {exc.colno}") from None
    return parse_app_config(raw)
