"""``sandloom add consumer`` — append an event view and ``@on`` handler."""

from __future__ import annotations

import ast
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sandloom.core.archcheck import api10_rules

from .event import parse_fields
from .layout import (
    _CHANNEL,
    _LINE,
    FIELD_TYPES,
    GeneratorError,
    Layout,
    _append,
    _call,
    _imports_present,
    _require_module,
    _write,
    camel,
)


@dataclass(frozen=True)
class _ProducerField:
    """One field of a producer's event. ``required``: the channel's schema
    demands it of every payload. The schema a producer class exports lists every
    field as required, a defaulted one included (``publish`` always sends it:
    ``wire_schema``), so only a hand-written exported schema has an optional
    field. ``defaulted``: the producer gives the field a default, which a view
    must repeat (SANDLOOM-C025). ``default`` is that default's source text;
    ``None`` on a defaulted field means it is computed (a call, a factory) and
    cannot be copied into a view."""

    name: str
    annotation: str
    required: bool
    defaulted: bool = False
    default: str | None = None


_SCALAR_DEFAULTS: dict[str, type] = {"str": str, "int": int}


def _schema_default(kind: str, spec: dict[str, Any]) -> str | None:
    """A JSON-schema ``default`` as Python source, only for the scalar kinds
    whose literal is the same text; anything else cannot be copied."""
    if "default" not in spec:
        return None
    value = spec["default"]
    if kind == "bool":
        return repr(value) if isinstance(value, bool) else None
    if kind == "float":
        return repr(float(value)) if type(value) in (int, float) else None
    scalar = _SCALAR_DEFAULTS.get(kind)
    if scalar is not None and type(value) is scalar:
        return repr(value)
    return None


def _field_call_default(node: ast.expr) -> ast.expr | None:
    """The default expression of a ``Field(...)`` call, else ``None``."""
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    name = (
        func.id
        if isinstance(func, ast.Name)
        else func.attr
        if isinstance(func, ast.Attribute)
        else None
    )
    if name != "Field":
        return None
    for kw in node.keywords:
        if kw.arg == "default":
            return kw.value
    if node.args:
        return node.args[0]
    return None


def _literal_default(node: ast.expr) -> str | None:
    """The source of a default that is a plain literal (or ``Field(default=...)``
    with one); ``None`` otherwise."""
    target = _field_call_default(node)
    if target is not None:
        node = target
    try:
        ast.literal_eval(node)
    except (ValueError, TypeError):  # not a literal; an unhashable set member
        return None
    return ast.unparse(node)


def _producer_fields(where: Layout, channel: str) -> tuple[list[_ProducerField], str]:
    """The producer's fields for a view: from the tree, else the exported
    schema; ``([], "")`` when neither is found."""
    for py in api10_rules.iter_python([where.modules_dir]):
        if "tests" in py.parts or "migrations" in py.parts:
            continue
        for event in api10_rules.event_classes(py):
            module = py.relative_to(where.modules_dir).parts[0]
            if event.channel == channel and channel.split(".", 1)[0] == module:
                return [
                    _ProducerField(
                        name,
                        annotation,
                        True,  # the wire schema requires every field it sends
                        name in event.optional,
                        _literal_default(event.defaults[name])
                        if name in event.defaults
                        else None,
                    )
                    for name, annotation in event.fields.items()
                ], f"{py.relative_to(where.modules_dir)}"
    exported = (
        where.shared_dir / "events" / f"{channel}.json" if where.shared_dir else None
    )
    if exported is not None and exported.is_file():
        schema = json.loads(exported.read_text(encoding="utf-8"))
        names = {
            "string": "str",
            "integer": "int",
            "number": "float",
            "boolean": "bool",
        }
        required = set(schema.get("required") or [])
        fields = []
        for prop, spec in (schema.get("properties") or {}).items():
            kind = (
                "UUID"
                if spec.get("format") == "uuid"
                else names.get(spec.get("type"), "str")
            )
            defaulted = prop not in required and "default" in spec
            fields.append(
                _ProducerField(
                    prop,
                    kind,
                    prop in required,
                    defaulted,
                    _schema_default(kind, spec) if defaulted else None,
                )
            )
        return fields, exported.name
    return [], ""


def _view_of_producer(
    found: list[_ProducerField], given: list[tuple[str, str]], source: str
) -> tuple[list[tuple[str, str, str | None]], list[str]]:
    """``(fields, skipped)`` of a view whose producer is known; each field is
    ``(name, annotation, default)``. Every required field of the producer stays
    (the channel's schema validates each payload against them, so a test event
    without one is refused; a producer class makes all its fields required). A
    defaulted field is written with the producer's default (a view field
    without one is SANDLOOM-C025); one whose default is computed cannot be
    written, so the generator refuses. An optional property of a hand-written
    exported schema with no ``default`` key becomes ``T | None = None``.
    ``--field`` may only name fields the producer sends with a matching type
    (a field it does not send fails every payload, and a different type fails
    SANDLOOM-C025), and narrows the optional ones of a hand-written schema.
    With no ``--field``, all the producer's fields; ``skipped`` names the
    optional ones whose default cannot be copied (a view may leave an optional
    field out)."""
    by_name = {field.name: field for field in found}
    unknown = [name for name, _ in given if name not in by_name]
    if unknown:
        raise GeneratorError(
            f"--field {', '.join(unknown)}: the producer ({source}) does not send "
            f"{'it' if len(unknown) == 1 else 'them'}; its fields are "
            f"{', '.join(by_name)}. A view field the producer never sends fails "
            "every payload of the channel: add it to the event first"
        )
    mismatched = [
        (name, annotation, by_name[name].annotation)
        for name, annotation in given
        if annotation != by_name[name].annotation
    ]
    if mismatched:
        parts = [
            f"{name} is {expected} in {source}, not {got}"
            for name, got, expected in mismatched
        ]
        raise GeneratorError(
            f"--field {', '.join(f'{n}:{g}' for n, g, _ in mismatched)}: "
            f"{'; '.join(parts)}. Drop --field or match the producer's type "
            "(a different type fails SANDLOOM-C025)"
        )
    named = dict(given)
    view: list[tuple[str, str, str | None]] = []
    skipped: list[str] = []
    for field in found:
        if field.required and field.defaulted and field.default is None:
            raise GeneratorError(
                f"the producer ({source}) gives {field.name} a computed default, "
                "which a generated view cannot copy: the channel's schema "
                "requires the field and a view field needs a default "
                "(SANDLOOM-C025). Write the view by hand"
            )
        if not field.required and field.defaulted and field.default is None:
            if field.name in named:
                raise GeneratorError(
                    f"--field {field.name}: the producer ({source}) gives it a "
                    "default a generated view cannot copy; write the field in "
                    "the view by hand, with its default"
                )
            if not named:
                skipped.append(field.name)
            continue
        if field.required or field.name in named or not named:
            if not field.required and not field.defaulted:
                view.append((field.name, f"{field.annotation} | None", "None"))
            else:
                view.append((field.name, field.annotation, field.default))
    return view, skipped


def add_consumer(
    module: str, channel: str, where: Layout, fields: list[str]
) -> list[Path]:
    """``sandloom add consumer <m> <channel>``: a view of ``channel`` and an
    ``@on`` handler in ``consumers.py``.

    The view's fields come from the producer (its class in the tree, else its
    exported schema), the required ones always (every field of a producer
    class), each with the producer's default; ``fields`` may only name fields
    the producer sends (refused otherwise) and narrows the optional properties
    of a hand-written schema. With
    no producer found they are ``fields`` plus ``tenant_id``
    (unless ``where`` is not tenant-scoped, ``--no-tenant``), the field ``add
    event`` writes by default; the scaffolded test builds the event from every
    field of the view."""
    directory = _require_module(where, module)
    if not _CHANNEL.fullmatch(channel):
        raise GeneratorError(f"not a versioned channel: {channel!r}")
    found, source = _producer_fields(where, channel)
    given = [(n, a) for n, a, _ in parse_fields(fields)]
    view_fields: list[tuple[str, str, str | None]]
    if found:
        view_fields, skipped = _view_of_producer(found, given, source)
        note = (
            f"the producer's required fields and the --field ones ({source})"
            if given
            else f"fields of the producer ({source})"
        )
        if skipped:
            note += f"; left out, their default is computed: {', '.join(skipped)}"
    elif given:
        view_fields = [(n, a, None) for n, a in given]
        note = "fields from --field"
        # No schema to read yet: `add event` will give the channel `tenant_id`
        # (unless --no-tenant), and a payload without it fails the channel's
        # schema in the test. The same default, so either order of the two
        # generators gives a passing test.
        if where.tenant_scoped and not any(n == "tenant_id" for n, _ in given):
            view_fields.append(("tenant_id", "UUID", None))
            note = "fields from --field, and tenant_id"
    else:
        raise GeneratorError(
            f"no producer schema for {channel!r} in this tree"
            + (f" or {where.shared_dir / 'events'}" if where.shared_dir else "")
            + ": pass the fields (--field name:type ...); "
            "the view is then marked unverified"
        )
    unverified = "" if found else "  # unverified: no producer schema was found"
    parts = channel.split(".")[1:-1]
    cls = "".join(camel(p) for p in parts) or camel(parts[0])
    handler = f"on_{'_'.join(parts)}"
    lines = [
        f'class {cls}(Event, channel="{channel}"):{unverified}',
        f'    """A view: {note}."""',
        "",
    ]
    lines += [
        f"    {n}: {a}" + ("" if d is None else f" = {d}") for n, a, d in view_fields
    ]
    # The group is named from the function: an explicit name= keeps the stream
    # position when the function is renamed (docs/modules/between/events.md).
    block = (
        "\n".join(lines)
        + f'\n\n\n@on({cls}, name="{handler}")\n'
        + f"async def {handler}(event: {cls}) -> None:\n"
        + '    """Runs once per event (durable), with the event\'s tenant bound."""\n'
    )
    imports = sorted(
        {
            imp
            for _, a, _ in view_fields
            if (imp := FIELD_TYPES.get(a.removesuffix(" | None"), ("", None))[1])
        }
    )
    path = directory / "consumers.py"
    needed = [*imports, "from sandloom.sdk import Event, on"]
    missing = _imports_present(path, needed)
    if missing:
        raise GeneratorError(f"{path} lacks {missing}: add the import(s), then re-run")
    stdlib = "\n".join(imports)
    header = (
        f'"""Consumers of the {module} module."""\n\n'
        + (stdlib + "\n\n" if stdlib else "")
        + "from sandloom.sdk import Event, on\n\n\n"
    )
    created = [_append(path, block, header=header)]
    tests_init = directory / "tests" / "__init__.py"
    if not tests_init.exists():  # `add module` writes it: never a `__init__.py.new`
        created.append(_write(tests_init, ""))
    created.append(
        _write(
            directory / "tests" / f"test_{handler}.py",
            _consumer_test(cls, handler, [(n, a) for n, a, _ in view_fields]),
        )
    )
    return created


#: A sample value per view field type and the names it imports, by module.
_SAMPLES: dict[str, tuple[str, dict[str, tuple[str, ...]]]] = {
    "str": ('"sample"', {}),
    "int": ("1", {}),
    "float": ("1.0", {}),
    "bool": ("True", {}),
    "UUID": ("uuid4()", {"uuid": ("uuid4",)}),
    "datetime": (
        "datetime(2026, 1, 1, tzinfo=UTC)",
        {"datetime": ("UTC", "datetime")},
    ),
    "date": ("date(2026, 1, 1)", {"datetime": ("date",)}),
    "Decimal": ('Decimal("1")', {"decimal": ("Decimal",)}),
}


def _consumer_test(cls: str, handler: str, view_fields: list[tuple[str, str]]) -> str:
    """The test of a scaffolded consumer: the same event delivered twice, applied
    once (``deliver`` keeps the envelope id across ``times``)."""
    modules: dict[str, set[str]] = {"typing": {"Any"}}
    arguments: list[str] = []
    marked = False
    for field, annotation in view_fields:
        sample = _SAMPLES.get(annotation.removesuffix(" | None"))
        if sample is None:  # a type with no sample: marked, never guessed
            arguments.append(f"{field}=None,  # a {annotation} value for {field}")
            marked = True
            continue
        value, needs = sample
        for module_name, names in needs.items():
            modules.setdefault(module_name, set()).update(names)
        arguments.append(f"{field}={value},")
    imports = "\n".join(
        f"from {m} import {', '.join(sorted(names))}"
        for m, names in sorted(modules.items())
    )
    one_line = f"{cls}({' '.join(arguments)[:-1]})" if arguments else f"{cls}()"
    if marked or len(f"    event = {one_line}") > _LINE:
        body = "\n".join(f"        {a}" for a in arguments)
        event = f"{cls}(\n{body}\n    )"
    else:
        event = one_line
    test = _call(
        f"async def test_{handler}_applies_a_redelivered_event_once",
        "client: Any, db: Any",
        " -> None:",
    )
    return f'''"""Tests of the {handler} consumer (sandloom.sdk.testing fixtures)."""

{imports}

from sandloom.sdk.testing import deliver

from ..consumers import {cls}


{test}
    event = {event}
    consumers = await deliver(event, times=2, session=db)
    assert consumers >= 1  # this consumer is registered for the channel
    # Then assert the handler's effect once: a row written, a counter at 1 and
    # not 2. Both deliveries carry one envelope id, so a durable consumer
    # applies the event once.
'''
