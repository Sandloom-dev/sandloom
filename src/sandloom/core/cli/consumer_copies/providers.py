"""Discovery of contract providers and event producers without composing them."""

from __future__ import annotations

import importlib
import importlib.util
import json
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

from pydantic import BaseModel

from sandloom.core.descriptors.module_names import installed_modules, module_name

from .provenance import _CONTRACT_ATTR, digest

_EVENT_CHANNEL = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+\.v[1-9][0-9]*$")


@dataclass
class Provider:
    contract: str
    impl: type
    package: str
    label: str


def _spec_name(value: Any) -> str | None:
    # ``type(value)`` first: a lazy proxy in a provider's namespace (the
    # settings object) loads itself on any attribute access, isinstance too.
    if not issubclass(type(value), type):
        return None
    spec = value.__dict__.get(_CONTRACT_ATTR)
    name = getattr(spec, "name", None)
    return name if isinstance(name, str) else None


def distribution_label(package: str) -> str:
    """The provider's distribution, else its import package (a source-tree
    or app-local provider)."""
    top = package.split(".", 1)[0]
    for module in installed_modules():
        if module.path in (package, top):
            return module.distribution
    return package


def importable_providers(
    source_root: Path | None, packages: Iterable[str] = ()
) -> dict[str, Provider]:
    """``{contract: provider}`` of every installed module, every top-level
    package of ``source_root`` and ``packages``: their ``contracts``
    submodule is imported (never composed, no ``register`` call). A contract
    two packages declare is left out (the composed app refuses it)."""
    candidates = [m.path for m in installed_modules()]
    if source_root is not None and source_root.is_dir():
        candidates += [
            child.name
            for child in sorted(source_root.iterdir())
            if (child / "__init__.py").is_file()
        ]
    candidates += list(packages)
    found: dict[str, Provider] = {}
    doubled: set[str] = set()
    for package in dict.fromkeys(candidates):
        for name, impl in _contracts_of(package).items():
            if name in found and found[name].package != package:
                doubled.add(name)
            found.setdefault(name, Provider(name, impl, package, ""))
    for name in doubled:
        del found[name]
    for provider in found.values():
        provider.label = distribution_label(provider.package)
    return found


def _contracts_module(
    package: str, sub: str = "contracts"
) -> tuple[ModuleType | None, str | None]:
    """``(the package's ``sub`` submodule, why it could not be imported)``:
    ``(None, None)`` for a package with none."""
    target = f"{package}.{sub}"
    try:
        if importlib.util.find_spec(target) is None:
            return None, None
    except (ImportError, ValueError):
        return None, None
    try:
        return importlib.import_module(target), None
    except (ImportError, RuntimeError, ValueError, TypeError, AttributeError) as exc:
        return None, f"{type(exc).__name__}: {exc}"


def failed_imports(packages: Iterable[str]) -> dict[str, str]:
    """``{package: why}`` of the packages whose ``contracts`` submodule does not
    import: such a provider is absent from :func:`importable_providers`."""
    failed: dict[str, str] = {}
    for package in packages:
        _module, why = _contracts_module(package)
        if why is not None:
            failed[package] = why
    return failed


def _contracts_of(package: str) -> dict[str, type]:
    module, _why = _contracts_module(package)
    if module is None:
        return {}  # an unimportable provider package is "absent" here
    out: dict[str, type] = {}
    for value in vars(module).values():
        name = _spec_name(value)
        if name is not None and value.__module__.startswith(package):
            out[name] = value
    return out


# --------------------------------------------------------------------------- #
# Event producers (ADR-0013 amendment)
# --------------------------------------------------------------------------- #


@dataclass
class EventProducer:
    """One concrete producer ``Event`` class discovered without importing SDK."""

    channel: str
    impl: type[BaseModel]
    package: str
    label: str


def _event_producer_channel(value: Any, package: str) -> str | None:
    """Channel name if ``value`` is a concrete producer ``Event`` of ``package``."""
    if not (issubclass(type(value), type) and issubclass(value, BaseModel)):
        return None
    channel = value.__dict__.get("channel")
    if not isinstance(channel, str) or not _EVENT_CHANNEL.fullmatch(channel):
        return None
    role = value.__dict__.get("__sandloom_resolved_role__") or getattr(
        value, "__sandloom_role__", None
    )
    if role not in ("auto", "producer", "view"):
        return None
    mod = getattr(value, "__module__", "")
    if not (mod == package or mod.startswith(package + ".")) or "._generated" in mod:
        return None
    if role == "view":
        return None
    if role == "auto" and channel.split(".", 1)[0] != module_name(package):
        return None
    return channel


def _events_module(package: str) -> ModuleType | None:
    module, _why = _contracts_module(package, "events")
    return module


def event_producers_of(package: str) -> dict[str, EventProducer]:
    """``{channel: EventProducer}`` for every concrete producer ``Event`` in
    ``package`` (its ``events`` submodule plus any already-imported submodule
    of ``package``, excluding ``tests``, ``migrations`` and ``_generated``)."""
    modules: list[ModuleType] = []
    ev_mod = _events_module(package)
    if ev_mod is not None:
        modules.append(ev_mod)
    for mod_name in sorted(sys.modules):
        if not (mod_name == package or mod_name.startswith(package + ".")):
            continue
        rest = mod_name[len(package) :]
        if ".tests" in rest or ".migrations" in rest or "._generated" in rest:
            continue
        mod = sys.modules.get(mod_name)
        if mod is not None and mod not in modules:
            modules.append(mod)
    label = distribution_label(package)
    out: dict[str, EventProducer] = {}
    for mod in modules:
        for value in list(vars(mod).values()):
            channel = _event_producer_channel(value, package)
            if channel is not None and channel not in out:
                out[channel] = EventProducer(channel, value, package, label)
    return out


def importable_event_producers(
    source_root: Path | None, packages: Iterable[str] = ()
) -> dict[str, EventProducer]:
    """``{channel: EventProducer}`` of every installed module, every top-level
    package of ``source_root`` and ``packages``."""
    candidates = [m.path for m in installed_modules()]
    if source_root is not None and source_root.is_dir():
        candidates += [
            child.name
            for child in sorted(source_root.iterdir())
            if (child / "__init__.py").is_file()
        ]
    candidates += list(packages)
    found: dict[str, EventProducer] = {}
    doubled: set[str] = set()
    for package in dict.fromkeys(candidates):
        for channel, producer in event_producers_of(package).items():
            if channel in found and found[channel].package != package:
                doubled.add(channel)
            found.setdefault(channel, producer)
    for channel in doubled:
        del found[channel]
    return found


def event_fingerprint(cls: type[BaseModel]) -> str:
    """16-char digest of ``cls``'s canonical wire schema."""
    wire_fn = getattr(cls, "wire_schema", None)
    schema = (
        wire_fn() if callable(wire_fn) else cls.model_json_schema(mode="serialization")
    )
    canonical = json.dumps(
        schema, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return digest(canonical)
