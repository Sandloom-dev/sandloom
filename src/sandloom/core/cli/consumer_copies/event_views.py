"""Generated event view class rendering (ADR-0013 amendment)."""

from __future__ import annotations

import enum
import inspect
import json
import uuid
from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel
from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined

import sandloom.core.cli.dto_copies as _dto_copies
import sandloom.core.contract_wire as _contract_wire

from .provenance import with_provenance
from .providers import EventProducer, event_fingerprint

_EVENT_DEFAULT_CONFIG: dict[str, Any] = {
    "extra": "forbid",
    "json_schema_serialization_defaults_required": True,
    "validate_by_name": True,
    "validate_by_alias": True,
    "serialize_by_alias": True,
    "allow_inf_nan": False,
}
_VIEW_FACTORIES: dict[Any, str] = {
    list: "list",
    dict: "dict",
    set: "set",
    frozenset: "frozenset",
    tuple: "tuple",
}
_VIEW_CONFIG_COPIED = (
    "title",
    "extra",
    "frozen",
    "populate_by_name",
    "validate_by_name",
    "validate_by_alias",
    "serialize_by_alias",
    "loc_by_alias",
    "str_to_lower",
    "str_to_upper",
    "str_strip_whitespace",
    "str_min_length",
    "str_max_length",
    "strict",
    "validate_assignment",
    "validate_default",
    "revalidate_instances",
    "from_attributes",
    "allow_inf_nan",
    "hide_input_in_errors",
)
_VIEW_FIELD_ATTRS = ("title", "description", "examples", "deprecated")


def _event_lines(channel: str, fingerprint: str) -> list[str]:
    line = f"event: {channel}  fingerprint: {fingerprint}"
    if len(line) + 2 <= _dto_copies.LINE:
        return [line]
    return [f"event: {channel}", f"fingerprint: {fingerprint}"]


def _producer_lines(label: str, where: str) -> list[str]:
    line = f"producer: {label} ({where})"
    if len(line) + 2 <= _dto_copies.LINE:
        return [line]
    return [f"producer: {label}", f"class: {where}"]


def _clean_docstring(cls: type, indent: str = "    ") -> str | None:
    doc = cls.__dict__.get("__doc__")
    if not isinstance(doc, str) or not doc.strip():
        return None
    text = inspect.cleandoc(doc).replace("\\", "\\\\").replace('"""', '\\"\\"\\"')
    lines = text.splitlines()
    if len(lines) == 1:
        return f'{indent}"""{lines[0]}"""'
    body = "\n".join(f"{indent}{line}".rstrip() for line in lines[1:])
    return f'{indent}"""{lines[0]}\n{body}\n{indent}"""'


def _event_class_header(name: str, channel: str) -> str:
    ch = json.dumps(channel)
    flat = f'class {name}(Event, channel={ch}, role="view"):'
    if len(flat) <= _dto_copies.LINE:
        return flat
    inner = f'    Event, channel={ch}, role="view"'
    if len(inner) <= _dto_copies.LINE:
        return f"class {name}(\n{inner}\n):"
    return f'class {name}(\n    Event,\n    channel={ch},\n    role="view",\n):'


def _render_view_default(
    where: str, info: FieldInfo, r: _dto_copies.Renderer
) -> dict[str, str]:
    factory = info.default_factory
    if factory is not None:
        if factory in _VIEW_FACTORIES:
            return {"default_factory": _VIEW_FACTORIES[factory]}
        if factory is uuid.uuid4:
            r.imports.need("uuid", "uuid4")
            return {"default_factory": "uuid4"}
        # Uncopyable callable default_factory (e.g. lambda: datetime.now(UTC)):
        # the producer always emits the field on the wire, so the read-only
        # view reads it directly without needing the factory.
        return {}
    if info.default is PydanticUndefined:
        return {}
    return {"default": r.value(info.default, where)}


def _wrap_string(text: str, indent: str = "            ") -> str:
    """Wrap a long string literal into parenthesised concatenated chunks that
    fit ``_dto_copies.LINE`` (88 cols) and pass ``ruff format --check``."""
    max_chunk = _dto_copies.LINE - len(indent) - 2  # quotes
    words = text.split(" ")
    chunks: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}" if current else word
        if (
            current
            and len(json.dumps(candidate + " ", ensure_ascii=False)) > max_chunk + 2
        ):
            chunks.append(current + " ")
            current = word
        else:
            current = candidate
    if current:
        chunks.append(current)
    inner = "\n".join(
        f"{indent}{json.dumps(chunk, ensure_ascii=False)}" for chunk in chunks
    )
    return f"(\n{inner}\n{indent[:-4]})"


def _view_field_attr_value(
    attr: str, found: Any, r: _dto_copies.Renderer, where: str
) -> str:
    rendered = r.value(found, where)
    if isinstance(found, str) and len(f"        {attr}={rendered},") > _dto_copies.LINE:
        return _wrap_string(found)
    return rendered


def _view_field_kwargs(
    name: str,
    info: FieldInfo,
    r: _dto_copies.Renderer,
    where: str,
    *,
    is_event: bool,
) -> dict[str, str]:
    kwargs = _render_view_default(where, info, r)
    if info.alias is not None and info.alias != name:
        kwargs["alias"] = json.dumps(info.alias)
    for attr in ("validation_alias", "serialization_alias"):
        alias = getattr(info, attr)
        if alias is not None and alias != info.alias:
            kwargs[attr] = r.value(alias, where)
    attrs = _VIEW_FIELD_ATTRS if is_event else (*_VIEW_FIELD_ATTRS, "exclude")
    for attr in attrs:
        found = getattr(info, attr)
        if found is not None and attr in info._attributes_set:
            kwargs[attr] = _view_field_attr_value(attr, found, r, where)
    if isinstance(info.json_schema_extra, dict):
        kwargs["json_schema_extra"] = r.value(info.json_schema_extra, where)
    for attr in ("frozen", "validate_default"):
        val = getattr(info, attr)
        if val is not None:
            kwargs[attr] = repr(val)
    if isinstance(info.discriminator, str):
        kwargs["discriminator"] = json.dumps(info.discriminator)
    kwargs.update(r.metadata(info.metadata, where))
    return kwargs


def _render_view_field(
    cls: type[BaseModel],
    name: str,
    info: FieldInfo,
    r: _dto_copies.Renderer,
    *,
    is_event: bool,
) -> str:
    where = f"{cls.__qualname__}.{name}"
    annotation = r.annotation(info.annotation, where)
    kwargs = _view_field_kwargs(name, info, r, where, is_event=is_event)
    if not kwargs:
        return "\n".join(_dto_copies.fit_lines(f"    {name}: {annotation}"))
    if list(kwargs) == ["default"]:
        return "\n".join(
            _dto_copies.fit_lines(f"    {name}: {annotation} = {kwargs['default']}")
        )
    if any("\n" in v for v in kwargs.values()):
        r.imports.need("pydantic", "Field")
        body = "".join(f"        {k}={v},\n" for k, v in kwargs.items())
        return f"    {name}: {annotation} = Field(\n{body}    )"
    return "\n".join(
        _dto_copies.fit_lines(f"    {name}: {annotation} = {r.field_call(kwargs)}")
    )


def _render_inline_enum(cls: type[enum.Enum], r: _dto_copies.Renderer) -> str:
    where = cls.__qualname__
    if issubclass(cls, enum.StrEnum):
        bases = r.imports.need("enum", "StrEnum")
    elif issubclass(cls, enum.IntEnum):
        bases = r.imports.need("enum", "IntEnum")
    else:
        enum_name = r.imports.need("enum", "Enum")
        mixin = (
            "str, " if issubclass(cls, str) else "int, " if issubclass(cls, int) else ""
        )
        bases = f"{mixin}{enum_name}"
    lines = [
        "\n".join(_dto_copies.fit_lines(f"    {name} = {r.value(member.value, where)}"))
        for name, member in cls.__members__.items()
    ]
    doc = _clean_docstring(cls)
    body = "\n".join(lines)
    if doc is not None:
        body = f"{doc}\n\n{body}"
    return f"class {r.resolver.copy_name(cls)}({bases}):\n{body or '    pass'}"


def _render_inline_model(cls: type[BaseModel], r: _dto_copies.Renderer) -> str:
    where = cls.__qualname__
    config = dict(cls.model_config)
    copied = {k: config[k] for k in _VIEW_CONFIG_COPIED if k in config}
    lines: list[str] = []
    doc = _clean_docstring(cls)
    if doc is not None:
        lines += [doc, ""]
    if copied:
        r.imports.need("pydantic", "ConfigDict")
        items = ", ".join(f"{k}={r.value(v, where)}" for k, v in copied.items())
        lines += [
            "\n".join(_dto_copies.fit_lines(f"    model_config = ConfigDict({items})")),
            "",
        ]
    lines += [
        _render_view_field(cls, name, info, r, is_event=False)
        for name, info in cls.model_fields.items()
    ]
    while lines and lines[-1] == "":
        lines.pop()
    r.imports.need("pydantic", "BaseModel")
    return f"class {r.resolver.copy_name(cls)}(BaseModel):\n" + (
        "\n".join(lines) or "    pass"
    )


def _inline_dependencies(cls: type) -> list[type]:
    if not (inspect.isclass(cls) and issubclass(cls, BaseModel)):
        return []
    out: list[type] = []
    for info in cls.model_fields.values():
        out += _contract_wire.nominal_types(info.annotation)
        if isinstance(info.default, enum.Enum):
            out.append(type(info.default))
    return out


def _topological_inline(classes: list[type]) -> list[type]:
    out: list[type] = []
    visiting: set[type] = set()

    def visit(cls: type) -> None:
        if cls in out or cls in visiting:
            return
        visiting.add(cls)
        for dep in _inline_dependencies(cls):
            if dep in classes:
                visit(dep)
        visiting.discard(cls)
        out.append(cls)

    for cls in classes:
        visit(cls)
    return out


def _render_inline_dtos(
    resolver: _dto_copies.Resolver, r: _dto_copies.Renderer
) -> tuple[list[str], list[str]]:
    """Discover transitive inline DTO/Enum dependencies and render them in
    topological order. Returns ``(blocks, rebuild_names)``."""
    index = 0
    while index < len(resolver.copied):
        dep = resolver.copied[index]
        if issubclass(dep, enum.Enum):
            _render_inline_enum(dep, r)
        elif issubclass(dep, BaseModel):
            _render_inline_model(dep, r)
        index += 1
    if not resolver.copied:
        return [], []
    order = _topological_inline(list(resolver.copied))
    position = {c: i for i, c in enumerate(order)}
    blocks: list[str] = []
    rebuild: list[str] = []
    for dep in order:
        if issubclass(dep, enum.Enum):
            blocks.append(_render_inline_enum(dep, r))
        elif issubclass(dep, BaseModel):
            blocks.append(_render_inline_model(dep, r))
            if any(
                d in position and position[d] >= position[dep]
                for d in _inline_dependencies(dep)
            ):
                rebuild.append(resolver.copy_name(dep))
    return blocks, rebuild


def render_event_view(
    producer: EventProducer,
    view_module: str,
    shared_packages: tuple[str, ...] = (_dto_copies.KERNEL_SHARED,),
) -> str:
    """Render a standalone ``role="view"`` Event module for ``producer`` under
    the provenance header (ADR-0013 amendment)."""
    cls = producer.impl
    resolver = _dto_copies.Resolver(
        provider_package=producer.package,
        dto_package=view_module,
        shared_packages=shared_packages,
    )
    imports = _dto_copies.Imports(("sandloom", view_module.split(".", 1)[0]))
    imports.need("sandloom.sdk", "Event")
    r = _dto_copies.Renderer(resolver, imports)

    event_fields = [
        _render_view_field(cls, name, info, r, is_event=True)
        for name, info in cls.model_fields.items()
    ]
    inline_blocks, rebuild = _render_inline_dtos(resolver, r)
    if inline_blocks:
        event_fields = [
            _render_view_field(cls, name, info, r, is_event=True)
            for name, info in cls.model_fields.items()
        ]

    config = dict(cls.model_config)
    extra_config = {
        k: config[k]
        for k in _VIEW_CONFIG_COPIED
        if k in config and config[k] != _EVENT_DEFAULT_CONFIG.get(k)
    }
    event_lines: list[str] = []
    doc = _clean_docstring(cls)
    if doc is not None:
        event_lines += [doc, ""]
    if extra_config:
        r.imports.need("pydantic", "ConfigDict")
        items = ", ".join(
            f"{k}={r.value(v, cls.__qualname__)}" for k, v in extra_config.items()
        )
        cfg_line = "\n".join(
            _dto_copies.fit_lines(f"    model_config = ConfigDict({items})")
        )
        event_lines += [cfg_line, ""]
    event_lines += event_fields
    while event_lines and event_lines[-1] == "":
        event_lines.pop()

    event_block = f"{_event_class_header(cls.__name__, producer.channel)}\n" + (
        "\n".join(event_lines) or "    pass"
    )
    blocks = [*inline_blocks, event_block]
    body = (
        f'"""Event view for ``{producer.channel}``.\n\n'
        f"Generated from ``{cls.__module__}.{cls.__qualname__}``.\n"
        f'"""\n\n'
        "from __future__ import annotations\n\n"
        f"{imports.render()}\n\n\n" + "\n\n\n".join(blocks) + "\n"
    )
    if rebuild:
        body += "\n\n" + "".join(
            f"{name}.model_rebuild()\n" for name in sorted(rebuild)
        )
    return with_provenance(
        body,
        [
            *_event_lines(producer.channel, event_fingerprint(cls)),
            *_producer_lines(producer.label, f"{cls.__module__}.{cls.__qualname__}"),
        ],
    )


def event_collision_problem(stem: str, channels: Iterable[str]) -> str:
    return (
        f"event view name collision: channels {' and '.join(sorted(channels))} both "
        f"map to {stem}.py; rename one channel"
    )
