"""``sandloom add event`` — append an event class to ``events.py``."""

from __future__ import annotations

import re
from pathlib import Path

from .layout import (
    _CLASS,
    _NAME,
    FIELD_TYPES,
    GeneratorError,
    Layout,
    _append,
    _imports_present,
    _require_module,
)


def parse_fields(specs: list[str]) -> list[tuple[str, str, str | None]]:
    """``["note_id:UUID", ...]`` -> ``[(name, annotation, import line)]``."""
    out = []
    for spec in specs:
        name, _, kind = spec.partition(":")
        if not _NAME.fullmatch(name) or kind not in FIELD_TYPES:
            raise GeneratorError(
                f"--field {spec!r}: expected name:type with type in "
                f"{', '.join(FIELD_TYPES)}"
            )
        annotation, imp = FIELD_TYPES[kind]
        out.append((name, annotation, imp))
    return out


def _class_block(
    cls: str, channel: str, fields: list[tuple[str, str, str | None]]
) -> str:
    lines = [f'class {cls}(Event, channel="{channel}"):']
    lines += [f"    {name}: {annotation}" for name, annotation, _ in fields]
    return "\n".join(lines) + "\n"


def event_channel(module: str, name: str) -> str:
    """The channel ``sandloom add event <module> <Name>`` declares."""
    channel = f"{module}.{_snake(name).replace('_', '.', 1)}.v1"
    if channel.count(".") < 2:
        channel = f"{module}.{_snake(name)}.v1"
    return channel


def add_event(module: str, name: str, where: Layout, fields: list[str]) -> list[Path]:
    """``sandloom add event <m> <Name>``: append a producer class to ``events.py``.

    The event carries ``tenant_id: UUID`` (bound as the consumer's tenant) unless
    ``where`` is not tenant-scoped (``--no-tenant``, an app without tenants):
    there a tenant-less event is legal, and a ``--field tenant_id:UUID`` is
    still written as given."""
    directory = _require_module(where, module)
    if not _CLASS.fullmatch(name):
        raise GeneratorError(f"the event name must be CamelCase: {name!r}")
    parsed = parse_fields(fields) or [
        (f"{_snake(name).split('_')[0]}_id", "UUID", "from uuid import UUID"),
    ]
    if where.tenant_scoped and not any(f[0] == "tenant_id" for f in parsed):
        parsed.append(("tenant_id", "UUID", "from uuid import UUID"))
    channel = event_channel(module, name)
    path = directory / "events.py"
    needed = sorted(
        {imp for _, _, imp in parsed if imp} | {"from sandloom.sdk import Event"}
    )
    missing = _imports_present(path, needed)
    if missing:
        raise GeneratorError(
            f"{path} lacks {missing}: add the import(s) at the top, then re-run"
        )
    stdlib = [line for line in needed if not line.startswith("from sandloom")]
    header = (
        f'"""Events of the {module} module (its own channels)."""\n\n'
        + ("\n".join(stdlib) + "\n\n" if stdlib else "")
        + "from sandloom.sdk import Event\n\n\n"
    )
    return [_append(path, _class_block(name, channel, parsed), header=header)]


def _snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()
