"""Consumer copies owned by the consuming distribution (ADR-0013, KB-20).

A module that ships as its own distribution (a top-level module package: the
framework's modules, an ecosystem module) holds what it consumes in a
reserved subpackage of its own package::

    <module>/_generated/contracts/<x_y_vN>.py            the stub
    <module>/_generated/contracts/<provider>_dto.py       the DTO copies
    <module>/_generated/contracts/<x_y_vN>.describe.json  the expectation

The module's ``consumes`` is the single source of the set (ADR-0013 decision
2). ``sandloom generate`` plans it twice:

- **before composition**, from the declarations' AST (module-level
  ``Contract(REF)`` and ``define_module(consumes=[...])``), so a module that
  imports a stub it has not generated yet still loads; the stubs and DTO
  copies are written from the importable providers, never composed;
- **after composition**, from the composed ``consumes``: the expectations
  narrowed to the methods each entry lists. The two sets must be equal, and
  an entry with no method list is refused with a fix naming ``consumes=``.
  A module-level client the module never names again is refused (a
  ``consumes`` entry for nothing); the copies of a contract no longer
  consumed are removed (``--check`` reports them).

An application (modules under ``<app>.modules``, stubs in
``<app>/shared/contracts``) is planned before composition too
(:func:`plan_shared`): the same AST scan finds the ``<app>.shared.contracts``
imports and ``consumes`` entries, and each missing stub is written from an
importable provider before the app loads; an import no importable provider
declares is refused naming the file and line (SANDLOOM-T018).

Every consumer file carries a provenance header whose digest covers the body
(decision 7), and every expectation the digest of its content, so a hand edit
is found without the provider. With the provider not importable (decision 5),
a committed copy whose digest verifies is kept; an edited or missing one is
refused (SANDLOOM-T018). ``sandloom check`` refuses any other file in
``_generated/`` (SANDLOOM-C032). DTO copies are
rendered in their final layout by the generator, never by the project's
formatter (decision 6). Kernel contract families (``<m>.claims.v1``,
``<m>.facts.v1``, only ``.v1``) have kernel-defined shapes and get no copy.
"""

from __future__ import annotations

import ast
import enum
import functools
import importlib
import importlib.util
import inspect
import json
import re
import sys
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

from pydantic import BaseModel
from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined

import sandloom.core.cli.dto_copies as _dto_copies
import sandloom.core.contract_compat as _contract_compat
import sandloom.core.contract_wire as _contract_wire
import sandloom.core.descriptors.generated_provenance as _provenance
from sandloom.core.descriptors.module_names import installed_modules, module_name
from sandloom.core.module_api import contract_schema

#: Bumped only when the rendered output changes (provenance header).
#: 3: a stub carries one argument ``TypedDict`` per command.
GENERATOR_FORMAT = 3
GENERATED = _provenance.GENERATED
EXPECTATION_SUFFIX = _provenance.EXPECTATION_SUFFIX
#: A consumed contract's copy cannot be generated or verified.
CODE = "SANDLOOM-T018"
FIRST_LINE = _provenance.FIRST_LINE
INIT = _provenance.INIT
#: The layout of an expectation file (2: it carries its own ``digest``).
EXPECTATION_FORMAT = 2
_CONTRACT_ATTR = "__sandloom_contract__"
_SKIPPED_DIRS = frozenset({GENERATED, "tests", "migrations", "__pycache__"})
_FIX_CONSUMES = (
    "state the methods it calls in define_module(consumes=["
    'ContractRequirement("{name}", methods=("<method>", ...))])'
)


@dataclass(frozen=True)
class Stubs:
    """The stub renderer and its compatibility rule
    (:mod:`sandloom.core.cli.generated`, which imports this module)."""

    render: Callable[[str, Any, _dto_copies.Resolver], str]
    problems: Callable[[str | None, str], list[str]]


@dataclass
class Planned:
    """One file to write, compare, keep or remove (the fields of
    ``Generated``)."""

    path: Path
    content: str
    code: str
    problems: list[str] = field(default_factory=list)
    #: an orphan copy no consumed contract stands for any more: deleted by
    #: ``sandloom generate``, reported by ``--check``
    remove: bool = False


def is_kernel_family(contract: str) -> bool:
    """``<m>.claims.v1`` / ``<m>.facts.v1``: kernel-shaped, never copied. Only
    ``.v1``: the runtime reserves exactly those names (claim authorities,
    access providers), so a ``<m>.claims.v2`` is an ordinary contract."""
    parts = contract.split(".")
    return len(parts) == 3 and parts[1] in ("claims", "facts") and parts[2] == "v1"


def stem_of(contract: str) -> str:
    return "_".join(contract.split("."))


def stem_collisions(contracts: Iterable[str]) -> dict[str, list[str]]:
    """``{stem: [contract, ...]}`` of the stems two contracts share (their
    Protocol name and constant collide too, ADR-0013 decision 8)."""
    by_stem: dict[str, list[str]] = {}
    for name in sorted(set(contracts)):
        by_stem.setdefault(stem_of(name), []).append(name)
    return {s: n for s, n in by_stem.items() if len(n) > 1}


def collision_problem(stem: str, names: Iterable[str]) -> str:
    return (
        f"stub name collision: contracts {' and '.join(sorted(names))} both map "
        f"to {stem}.py (and one Protocol and constant); rename one contract"
    )


# --------------------------------------------------------------------------- #
# Provenance header
# --------------------------------------------------------------------------- #


digest = _provenance.digest
read_header = _provenance.read_header
verify = _provenance.verify


def with_provenance(text: str, lines: Iterable[str]) -> str:
    """``text`` (a rendered stub or DTO module) under the provenance header,
    its legacy one-line header replaced; the digest covers the body."""
    legacy = _dto_copies.HEADER
    body = text[len(legacy) :] if text.startswith(legacy) else text
    head = [
        FIRST_LINE,
        *(f"# {line}" for line in lines),
        f"# generator: format {GENERATOR_FORMAT}  digest {digest(body)}",
    ]
    return "\n".join(head) + "\n" + body


def _json_format(doc: Mapping[str, Any]) -> str:
    """An expectation's generator format and its own layout's format."""
    return f"{doc.get('generator_format')}, expectation {doc.get('format')}"


def explain_diff(old: str | None, new: str) -> str:
    """Why a consumer file differs: a generator change (the contract
    fingerprint unchanged, another generator format) or a contract change;
    ``""`` for a file without provenance."""
    if old is None:
        return ""
    before: tuple[Any, Any]
    after: tuple[Any, Any]
    if old.lstrip().startswith("{") and new.lstrip().startswith("{"):
        try:
            a, b = json.loads(old), json.loads(new)
        except ValueError:
            return ""
        if not isinstance(a, dict) or not isinstance(b, dict):
            return ""
        kind = "contract"
        before = (a.get("fingerprint"), _json_format(a))
        after = (b.get("fingerprint"), _json_format(b))
    else:
        meta_a, _ = read_header(old)
        meta_b, _ = read_header(new)
        if not meta_a or not meta_b:
            return ""
        kind = "event" if meta_b.get("event") else "contract"
        before = (
            meta_a.get("fingerprint"),
            meta_a.get("format"),
        )
        after = (
            meta_b.get("fingerprint"),
            meta_b.get("format"),
        )
    if before[0] and before[0] == after[0] and before[1] != after[1]:
        return (
            f": generator change (format {before[1]} -> {after[1]}), {kind} "
            f"fingerprint unchanged ({before[0]})"
        )
    if before[0] != after[0]:
        return f": {kind} change ({before[0]} -> {after[0]})"
    return f": same {kind} and generator format (edited by hand?)"


# --------------------------------------------------------------------------- #
# Providers, found without composing them
# --------------------------------------------------------------------------- #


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


def _contracts_module(package: str) -> tuple[ModuleType | None, str | None]:
    """``(the package's contracts submodule, why it could not be imported)``:
    ``(None, None)`` for a package with none."""
    target = f"{package}.contracts"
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
# Event producers and generated event view classes (ADR-0013 amendment)
# --------------------------------------------------------------------------- #

_EVENT_CHANNEL = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+\.v[1-9][0-9]*$")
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
    target = f"{package}.events"
    try:
        if importlib.util.find_spec(target) is None:
            return None
    except (ImportError, ValueError):
        return None
    try:
        return importlib.import_module(target)
    except (ImportError, RuntimeError, ValueError, TypeError, AttributeError):
        return None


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


# --------------------------------------------------------------------------- #
# The planned set: what a module's declarations consume (AST, no import)
# --------------------------------------------------------------------------- #


@dataclass
class StaticPlan:
    """What one module's declarations say it consumes."""

    names: dict[str, str] = field(default_factory=dict)  # contract -> where
    #: generated stems the module imports (``<pkg>._generated.contracts.<x>``)
    imported: dict[str, str] = field(default_factory=dict)  # stem -> where
    #: declared ``consumes_events`` channels (channel -> where)
    event_channels: dict[str, str] = field(default_factory=dict)
    #: generated event view stems the module imports (``...events.<x>``)
    imported_events: dict[str, str] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)


def _module_files(directory: Path) -> list[Path]:
    return [
        path
        for path in sorted(directory.rglob("*.py"))
        if not _SKIPPED_DIRS.intersection(path.relative_to(directory).parts[:-1])
    ]


def _dotted(package: str, directory: Path, path: Path) -> str:
    rel = path.relative_to(directory).with_suffix("").parts
    parts = [package, *rel]
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _absolute(node: ast.ImportFrom, current: str, is_package: bool) -> str:
    if not node.level:
        return node.module or ""
    base = current.split(".")
    keep = len(base) - node.level + (1 if is_package else 0)
    parts = base[: max(keep, 0)]
    return ".".join([*parts, node.module] if node.module else parts)


class _File:
    """One parsed source file of the module: its imports and constants."""

    def __init__(self, package: str, directory: Path, path: Path) -> None:
        self.path = path
        self.dotted = _dotted(package, directory, path)
        self.tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        is_package = path.name == "__init__.py"
        self.imports: dict[str, str] = {}
        self.constants: dict[str, str] = {}
        for node in self.tree.body:
            if isinstance(node, ast.ImportFrom):
                base = _absolute(node, self.dotted, is_package)
                for alias in node.names:
                    self.imports[alias.asname or alias.name] = f"{base}.{alias.name}"
            elif (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        self.constants[target.id] = node.value.value


class _Planner:
    """Reads the consumed contracts of one module package from its AST."""

    def __init__(
        self,
        package: str,
        directory: Path,
        stems: Mapping[str, list[str]],
        prefix: str | None = None,
        event_prefix: str | None = None,
    ) -> None:
        self.package = package
        self.directory = directory
        self.stems = stems
        self.files = {
            f.dotted: f
            for f in (_File(package, directory, p) for p in _module_files(directory))
        }
        self.plan = StaticPlan()
        #: the package the stubs are imported from: the module's own
        #: ``_generated.contracts``, or an application's ``<app>.shared.contracts``
        self.prefix = prefix or f"{package}.{GENERATED}.contracts"
        self.event_prefix = event_prefix or f"{package}.{GENERATED}.events"

    def where(self, file: _File, node: ast.AST) -> str:
        rel = file.path.relative_to(self.directory.parent)
        return f"{rel}:{getattr(node, 'lineno', 0)}"

    def run(self) -> StaticPlan:
        clients: list[tuple[_File, str, ast.AST, str | None]] = []
        for file in self.files.values():
            self._imports(file)
            for node in file.tree.body:
                value = (
                    node.value if isinstance(node, ast.Assign | ast.AnnAssign) else None
                )
                if (
                    isinstance(value, ast.Call)
                    and _called(value) == "Contract"
                    and value.args
                ):
                    contract = self._reference(file, value.args[0], node)
                    clients += [(file, name, node, contract) for name in _targets(node)]
            for call in ast.walk(file.tree):
                if isinstance(call, ast.Call) and _called(call) == "define_module":
                    for keyword in call.keywords:
                        if keyword.arg == "consumes":
                            self._consumes(file, keyword.value)
                        elif keyword.arg == "consumes_events":
                            self._consumes_events(file, keyword.value)
        self._unused(clients)
        return self.plan

    def _unused(self, clients: list[tuple[_File, str, ast.AST, str | None]]) -> None:
        """A module-level ``x = Contract(REF)`` no file of the module ever
        names again: a consumes entry for nothing (ADR-0013 decision 2)."""
        if not clients:
            return
        named: set[str] = set()
        for file in self.files.values():
            named |= _names_read(file.tree)
        for file, name, node, contract in clients:
            if name in named:
                continue
            self.plan.problems.append(
                f"{self.where(file, node)}: {name} = Contract(...) is never used, "
                f"so {self.package} consumes {contract or 'a contract'} for "
                "nothing: call it, or drop the declaration"
            )

    def _imports(self, file: _File) -> None:
        for node in ast.walk(file.tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            base = _absolute(node, file.dotted, file.path.name == "__init__.py")
            if base == self.prefix:
                for alias in node.names:
                    self.plan.imported.setdefault(alias.name, self.where(file, node))
            elif base.startswith(self.prefix + "."):
                stem = base[len(self.prefix) + 1 :].split(".")[0]
                self.plan.imported.setdefault(stem, self.where(file, node))
            elif base == self.event_prefix:
                for alias in node.names:
                    self.plan.imported_events.setdefault(
                        alias.name, self.where(file, node)
                    )
            elif base.startswith(self.event_prefix + "."):
                stem = base[len(self.event_prefix) + 1 :].split(".")[0]
                self.plan.imported_events.setdefault(stem, self.where(file, node))

    def _consumes_events(self, file: _File, value: ast.expr) -> None:
        if not isinstance(value, ast.List | ast.Tuple):
            self.plan.problems.append(
                f"{self.where(file, value)}: consumes_events= is not a literal list, "
                "so the generator cannot plan event views before composition: write "
                "it as a list of channel names"
            )
            return
        for item in value.elts:
            channel = self._resolve_event_channel(file, item)
            if channel is None:
                self.plan.problems.append(
                    f"{self.where(file, item)}: the consumed event channel cannot be "
                    "read from the declaration (name it with a string literal or "
                    "module constant)"
                )
            elif not _EVENT_CHANNEL.fullmatch(channel):
                self.plan.problems.append(
                    f"{self.where(file, item)}: {channel!r} is not a versioned "
                    "event channel (<module>.<event>.vN)"
                )
            else:
                self.plan.event_channels.setdefault(channel, self.where(file, item))

    def _resolve_event_channel(self, file: _File, node: ast.expr) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name):
            if node.id in file.constants:
                return file.constants[node.id]
            origin = file.imports.get(node.id)
            if origin is not None:
                module, _, attr = origin.rpartition(".")
                source = self.files.get(module)
                if source is not None and attr in source.constants:
                    return source.constants[attr]
        return None

    def _consumes(self, file: _File, value: ast.expr) -> None:
        if not isinstance(value, ast.List | ast.Tuple):
            self.plan.problems.append(
                f"{self.where(file, value)}: consumes= is not a literal list, so "
                "the generator cannot plan it before composition: write it as a "
                "list of ContractRequirement(...)"
            )
            return
        for item in value.elts:
            target = item
            if isinstance(item, ast.Call) and _called(item) == "ContractRequirement":
                if not item.args:
                    continue
                target = item.args[0]
            self._reference(file, target, item)

    def _reference(self, file: _File, node: ast.expr, at: ast.AST) -> str | None:
        name = self._resolve(file, node)
        if name is None:
            self.plan.problems.append(
                f"{self.where(file, at)}: the consumed contract cannot be read "
                "from the declaration (name it with a string literal, a module "
                "constant or a generated reference)"
            )
        elif name:
            self.plan.names.setdefault(name, self.where(file, at))
        return name

    def _resolve(self, file: _File, node: ast.expr) -> str | None:
        """The contract name an expression stands for (``""``: a stem that
        maps to no known contract, already reported)."""
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Attribute) and node.attr == "name":
            return self._resolve(file, node.value)
        if not isinstance(node, ast.Name):
            return None
        if node.id in file.constants:
            return file.constants[node.id]
        origin = file.imports.get(node.id)
        if origin is None:
            return None
        module, _, attr = origin.rpartition(".")
        source = self.files.get(module)
        if source is not None and attr in source.constants:
            return source.constants[attr]
        if ".contracts." in f"{module}." or module.endswith(".contracts"):
            stem = module.rsplit(".", 1)[-1]
            names = self.stems.get(stem, [])
            if len(names) == 1:
                return names[0]
            if len(names) > 1:
                self.plan.problems.append(collision_problem(stem, names))
                return ""
            self.plan.problems.append(
                f"{module}: no importable provider declares a contract with the "
                f"stub {stem!r} and no copy is committed"
            )
            return ""
        return None


def _targets(node: ast.AST) -> list[str]:
    """The plain names a module-level assignment binds."""
    if isinstance(node, ast.AnnAssign):
        return [node.target.id] if isinstance(node.target, ast.Name) else []
    if isinstance(node, ast.Assign):
        return [t.id for t in node.targets if isinstance(t, ast.Name)]
    return []


def _names_read(tree: ast.AST) -> set[str]:
    """Every name a file reads, imports by name or reaches as an attribute."""
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Store):
            out.add(node.id)
        elif isinstance(node, ast.Attribute):
            out.add(node.attr)
        elif isinstance(node, ast.alias):
            out.add(node.name.rsplit(".", 1)[-1])
    return out


def _called(call: ast.Call) -> str | None:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def static_plan(
    package: str,
    directory: Path,
    stems: Mapping[str, list[str]],
    prefix: str | None = None,
    event_prefix: str | None = None,
) -> StaticPlan:
    """The contracts and event channels ``package``'s declarations consume,
    read from its AST (``stems`` maps a generated stub's stem to the contracts
    it may stand for; ``prefix`` / ``event_prefix``: the packages its copies
    are imported from, default the module's own ``_generated``)."""
    return _Planner(package, directory, stems, prefix, event_prefix).run()


def committed_contracts(out_dir: Path) -> list[str]:
    """The contracts of the expectations committed in ``out_dir``."""
    names = []
    for path in sorted(out_dir.glob(f"*{EXPECTATION_SUFFIX}")):
        try:
            names.append(str(json.loads(path.read_text(encoding="utf-8"))["contract"]))
        except (OSError, ValueError, KeyError):
            continue
    return names


# --------------------------------------------------------------------------- #
# Rendering one module's copies
# --------------------------------------------------------------------------- #


def stub_file(
    contract: str, provider: Provider, resolver: _dto_copies.Resolver, stubs: Stubs
) -> str:
    """The stub of ``contract`` as every writer writes it (provenance header)."""
    body = stubs.render(contract, provider.impl, resolver)
    impl = provider.impl
    return with_provenance(
        body,
        [
            *_contract_lines(contract, contract_schema(impl).hash),
            *_provider_lines(provider.label, f"{impl.__module__}.{impl.__qualname__}"),
        ],
    )


def _contract_lines(contract: str, fingerprint: str) -> list[str]:
    """``contract: <name>  fingerprint: <hash>``, two lines past 88 columns."""
    line = f"contract: {contract}  fingerprint: {fingerprint}"
    if len(line) + 2 <= _dto_copies.LINE:
        return [line]
    return [f"contract: {contract}", f"fingerprint: {fingerprint}"]


def _provider_lines(label: str, where: str) -> list[str]:
    """``provider: <label> (<where>)``; two lines (``provider``, ``class``)
    when one would pass the 88 columns a generated file keeps to."""
    line = f"provider: {label} ({where})"
    if len(line) + 2 <= _dto_copies.LINE:
        return [line]
    return [f"provider: {label}", f"class: {where}"]


def dto_file(
    short: str, resolver: _dto_copies.Resolver, providers: Iterable[Provider]
) -> str:
    """The DTO copies module of provider module ``short`` (provenance header,
    final layout: never the project's formatter)."""
    group = sorted(providers, key=lambda p: p.contract)
    label = group[0].label if group else "?"
    package = resolver.provider_package
    return with_provenance(
        _dto_copies.render_module(short, resolver),
        [
            *(
                line
                for p in group
                for line in _contract_lines(p.contract, contract_schema(p.impl).hash)
            ),
            *_provider_lines(label, package),
        ],
    )


def _narrowed(describe: Mapping[str, Any], methods: Iterable[str]) -> dict[str, Any]:
    wanted = set(methods)
    out = dict(describe)
    for key in ("methods", "codecs"):
        section = describe.get(key)
        if isinstance(section, Mapping):
            out[key] = {k: v for k, v in section.items() if k in wanted}
    return out


def _classes(impl: Any) -> dict[str, type]:
    """``{"<module>:<qualname>": class}`` of every model and Enum the
    provider's signatures name, nested ones included."""
    out: dict[str, type] = {}
    for runtime in contract_schema(impl).methods.values():
        for annotation in (*runtime.annotations.values(), runtime.returns):
            for cls in _contract_wire.nominal_types(annotation):
                out.setdefault(_dto_copies.origin_of(cls), cls)
    return out


def _with_extra(node: Any, classes: Mapping[str, type]) -> Any:
    """``node`` (a describe fragment) with each model's ``extra`` recorded
    when its class closes or opens it (``extra="forbid"``: a field added to
    it breaks an older copy, ADR-0013 decision 3)."""
    if isinstance(node, list):
        return [_with_extra(item, classes) for item in node]
    if not isinstance(node, dict):
        return node
    out = {k: _with_extra(v, classes) for k, v in node.items()}
    if out.get("k") == "model" and isinstance(out.get("ref"), str):
        config = getattr(classes.get(out["ref"]), "model_config", None)
        extra = config.get("extra") if isinstance(config, Mapping) else None
        if extra in ("forbid", "allow"):
            out["extra"] = str(extra)
    return out


def expectation(provider: Provider, methods: Iterable[str]) -> dict[str, Any]:
    """The ``.describe.json`` beside a stub: the provider's describe entry
    restricted to the consumed methods (decision 3; B2's forward-compatible
    shape, a ``describe`` key with room for ``dtos`` and ``docs``), with the
    digest of its content (a hand edit is found without the provider)."""
    schema = contract_schema(provider.impl)
    impl = provider.impl
    describe = schema.describe()
    doc = {
        "format": EXPECTATION_FORMAT,
        "contract": provider.contract,
        "fingerprint": schema.hash,
        "provider": {
            "distribution": provider.label,
            "class": f"{impl.__module__}.{impl.__qualname__}",
        },
        "generator_format": GENERATOR_FORMAT,
        "methods": sorted(set(methods)),
        "describe": _with_extra(_narrowed(describe, methods), _classes(impl)),
    }
    return _provenance.signed_expectation(doc)


def stub_problems(
    old: str | None, new: str, methods: Iterable[str] | None, stubs: Stubs
) -> list[str]:
    """A consumed method removed or changed in a regenerated copy (the
    methods the consumer does not list are not its business)."""
    problems = stubs.problems(old, new)
    if methods is None:
        return problems
    wanted = set(methods)
    return [p for p in problems if p.split("'")[1] in wanted]


@dataclass
class ModuleCopies:
    """Inputs of one consuming module's copies."""

    package: str
    directory: Path
    #: consumed contract -> its method list (``None``: not known yet, before
    #: composition; no expectation is written)
    uses: Mapping[str, tuple[str, ...] | None]
    providers: Mapping[str, Provider]
    stubs: Stubs
    shared_packages: tuple[str, ...] = (_dto_copies.KERNEL_SHARED,)

    @property
    def out_dir(self) -> Path:
        return self.directory / GENERATED / "contracts"


def module_files(spec: ModuleCopies) -> list[Planned]:
    """Every generated file of one consuming module's copies, with its verdict."""
    out_dir = spec.out_dir
    names = sorted(n for n in spec.uses if not is_kernel_family(n))
    if not names:
        return []
    out: list[Planned] = [
        Planned(spec.directory / GENERATED / "__init__.py", INIT, CODE),
        Planned(out_dir / "__init__.py", INIT, CODE),
    ]
    for stem, same in stem_collisions(names).items():
        out.append(
            Planned(out_dir / f"{stem}.py", "", CODE, [collision_problem(stem, same)])
        )
    collided = {n for g in stem_collisions(names).values() for n in g}
    by_short: dict[str, list[Provider]] = {}
    for name in names:
        if name in collided:
            continue
        methods = spec.uses[name]
        if methods is not None and not methods:
            out.append(
                Planned(
                    out_dir / f"{stem_of(name)}{EXPECTATION_SUFFIX}",
                    "",
                    CODE,
                    [
                        f"{spec.package} consumes {name} with no method list (a "
                        "call the generator cannot resolve: .client(), getattr, a "
                        "client passed on); " + _FIX_CONSUMES.format(name=name)
                    ],
                )
            )
            continue
        provider = spec.providers.get(name)
        if provider is None:
            out += keep_committed(spec.package, name, out_dir)
            continue
        by_short.setdefault(module_name(provider.package), []).append(provider)
    for short, group in sorted(by_short.items()):
        out += _render_group(spec, short, group)
    return out


def _render_group(
    spec: ModuleCopies, short: str, group: list[Provider]
) -> list[Planned]:
    out_dir = spec.out_dir
    stem_dto = _dto_copies.dto_module_stem(short)
    resolver = _dto_copies.Resolver(
        provider_package=group[0].package,
        dto_package=f"{spec.package}.{GENERATED}.contracts.{stem_dto}",
        shared_packages=spec.shared_packages,
    )
    refused: list[str] = []
    for provider in group:  # every DTO placed before any stub is final
        try:
            stub_file(provider.contract, provider, resolver, spec.stubs)
        except _dto_copies.CopyError as exc:
            refused.append(f"{provider.contract}: {exc}")
    out: list[Planned] = []
    for provider in group:
        stem = stem_of(provider.contract)
        methods = spec.uses[provider.contract]
        path = out_dir / f"{stem}.py"
        content = (
            ""
            if refused
            else stub_file(provider.contract, provider, resolver, spec.stubs)
        )
        item = Planned(path, content, "SANDLOOM-T007", list(refused))
        current = path.read_text(encoding="utf-8") if path.is_file() else None
        if content:
            item.problems += stub_problems(current, content, methods, spec.stubs)
        out.append(item)
        if methods is not None:
            out.append(
                Planned(
                    out_dir / f"{stem}{EXPECTATION_SUFFIX}",
                    _contract_compat.render_snapshot(expectation(provider, methods)),
                    "SANDLOOM-T004",
                )
            )
    if resolver.copied and not refused:
        try:
            text = dto_file(short, resolver, group)
            problems: list[str] = []
        except _dto_copies.CopyError as exc:
            text, problems = "", [str(exc)]
        out.append(
            Planned(out_dir / f"{stem_dto}.py", text, _dto_copies.CODE, problems)
        )
    return out


def keep_committed(package: str, contract: str, out_dir: Path) -> list[Planned]:
    """No importable provider: keep the committed copy when its digest
    verifies; refuse an edited or missing one (SANDLOOM-T018)."""
    stem = stem_of(contract)
    stub = out_dir / f"{stem}.py"
    owner = contract.split(".", 1)[0]
    if not stub.is_file():
        return [
            Planned(
                stub,
                "",
                CODE,
                [
                    f"{package} consumes {contract}; its provider (module "
                    f"{owner!r}) is not importable here and no copy is committed: "
                    "install the provider as a development dependency of "
                    f"{package}, or commit the copy generated where it is installed"
                ],
            )
        ]
    out: list[Planned] = []
    expectation_path = out_dir / f"{stem}{EXPECTATION_SUFFIX}"
    paths = [stub, *_dto_files_of(stub)]
    if expectation_path.is_file():
        paths.append(expectation_path)
    for path in paths:
        text = path.read_text(encoding="utf-8")
        item = Planned(path, text, CODE)
        problem = (
            _provenance.verify_expectation(text)
            if path.name.endswith(EXPECTATION_SUFFIX)
            else verify(text)
        )
        if problem:
            item.problems.append(
                f"committed copy of {contract} (provider module {owner!r} not "
                f"importable here): {problem}; regenerate it where the provider "
                "is installed"
            )
        out.append(item)
    return out


def _dto_files_of(stub: Path) -> list[Path]:
    found: list[Path] = []
    for line in stub.read_text(encoding="utf-8").splitlines():
        if line.startswith("from ") and f".{GENERATED}.contracts." in line:
            path = stub.parent / f"{line.split()[1].rsplit('.', 1)[-1]}.py"
            if path.is_file() and path not in found:
                found.append(path)
    return found


# --------------------------------------------------------------------------- #
# A tree of module distributions
# --------------------------------------------------------------------------- #


def _stems(
    providers: Mapping[str, Provider], out_dirs: Iterable[Path]
) -> dict[str, list[str]]:
    names = set(providers)
    for out_dir in out_dirs:
        names.update(committed_contracts(out_dir))
    by_stem: dict[str, list[str]] = {}
    for name in sorted(names):
        by_stem.setdefault(stem_of(name), []).append(name)
    return by_stem


def _import_problems(
    package: str, plan: StaticPlan, wanted: Iterable[str], out_dir: Path
) -> list[Planned]:
    """An import of a generated stem no consumed contract stands for."""
    stems = {stem_of(n) for n in wanted}
    shorts = {f"{n.split('.', 1)[0]}_dto" for n in wanted}
    out: list[Planned] = []
    for stem, where in sorted(plan.imported.items()):
        if stem in stems or stem in shorts or stem == "__init__":
            continue
        out.append(
            Planned(
                out_dir / f"{stem}.py",
                "",
                CODE,
                [
                    f"{where}: {package} imports {package}.{GENERATED}.contracts."
                    f"{stem}, which no consumes entry stands for: declare the "
                    "contract (Contract(REF) at module level, or define_module("
                    "consumes=[...])), or drop the import"
                ],
            )
        )
    return out


def keep_committed_event(package: str, channel: str, out_dir: Path) -> list[Planned]:
    """No importable event producer: keep the committed view when its digest
    verifies; refuse an edited or missing one (SANDLOOM-T018)."""
    stem = stem_of(channel)
    path = out_dir / f"{stem}.py"
    owner = channel.split(".", 1)[0]
    if not path.is_file():
        return [
            Planned(
                path,
                "",
                CODE,
                [
                    f"{package} consumes event {channel}; its producer (module "
                    f"{owner!r}) is not importable here and no view is committed: "
                    "install the producer as a development dependency of "
                    f"{package}, or commit the view generated where it is installed"
                ],
            )
        ]
    text = path.read_text(encoding="utf-8")
    item = Planned(path, text, CODE)
    problem = verify(text)
    if problem:
        item.problems.append(
            f"committed view of {channel} (producer module {owner!r} not "
            f"importable here): {problem}; regenerate it where the producer "
            "is installed"
        )
    return [item]


def module_event_files(
    package: str,
    directory: Path,
    channels: Iterable[str],
    producers: Mapping[str, EventProducer],
    shared_packages: tuple[str, ...] = (_dto_copies.KERNEL_SHARED,),
) -> list[Planned]:
    """Every generated event view file of one consuming module distribution."""
    names = sorted(set(channels))
    if not names:
        return []
    out_dir = directory / GENERATED / "events"
    out: list[Planned] = [
        Planned(directory / GENERATED / "__init__.py", INIT, CODE),
        Planned(out_dir / "__init__.py", INIT, CODE),
    ]
    collisions = stem_collisions(names)
    for stem, same in collisions.items():
        out.append(
            Planned(
                out_dir / f"{stem}.py", "", CODE, [event_collision_problem(stem, same)]
            )
        )
    collided = {n for g in collisions.values() for n in g}
    for channel in names:
        if channel in collided:
            continue
        producer = producers.get(channel)
        if producer is None:
            out += keep_committed_event(package, channel, out_dir)
            continue
        stem = stem_of(channel)
        try:
            text = render_event_view(
                producer,
                f"{package}.{GENERATED}.events.{stem}",
                shared_packages,
            )
            problems: list[str] = []
        except _dto_copies.CopyError as exc:
            text, problems = "", [f"{channel}: {exc}"]
        out.append(Planned(out_dir / f"{stem}.py", text, "SANDLOOM-T005", problems))
    return out


def _event_import_problems(
    package: str, plan: StaticPlan, wanted: Iterable[str], out_dir: Path
) -> list[Planned]:
    """An import of a generated event stem no consumes_events entry stands for."""
    stems = {stem_of(n) for n in wanted}
    out: list[Planned] = []
    for stem, where in sorted(plan.imported_events.items()):
        if stem in stems or stem == "__init__":
            continue
        out.append(
            Planned(
                out_dir / f"{stem}.py",
                "",
                CODE,
                [
                    f"{where}: {package} imports {package}.{GENERATED}.events."
                    f"{stem}, which no consumes_events entry stands for: declare "
                    "the channel in define_module(consumes_events=[...]), or drop "
                    "the import"
                ],
            )
        )
    return out


def _merge_planned(items: list[Planned]) -> list[Planned]:
    """Deduplicate identical ``__init__.py`` entries when both contracts and
    events are planned in one module."""
    seen: set[Path] = set()
    out: list[Planned] = []
    for item in items:
        if item.path.name == "__init__.py" and not item.problems:
            if item.path in seen:
                continue
            seen.add(item.path)
        out.append(item)
    return out


def static_event_plan(
    modules: Mapping[str, Path], source_root: Path | None
) -> dict[str, set[str]]:
    """``{package: planned event channels}`` declared in ``consumes_events``."""
    out: dict[str, set[str]] = {}
    for package, directory in sorted(modules.items()):
        plan = static_plan(package, directory, {})
        short = module_name(package)
        out[package] = {
            ch for ch in plan.event_channels if ch.split(".", 1)[0] != short
        }
    return out


def plan_static(
    modules: Mapping[str, Path],
    source_root: Path | None,
    stubs: Stubs,
    shared_packages: tuple[str, ...] = (_dto_copies.KERNEL_SHARED,),
) -> tuple[list[Planned], dict[str, set[str]]]:
    """Before composition: the stubs, DTO copies and event views of every
    module in ``modules`` (``{package: directory}``), from its declarations'
    AST and the importable providers/producers; and ``{package: planned
    contracts}``."""
    providers = importable_providers(source_root, modules)
    stems = _stems(providers, (d / GENERATED / "contracts" for d in modules.values()))
    scans = {
        package: static_plan(package, directory, stems)
        for package, directory in sorted(modules.items())
    }
    needs_events = any(p.event_channels or p.imported_events for p in scans.values())
    event_producers = (
        importable_event_producers(source_root, modules) if needs_events else {}
    )
    out: list[Planned] = []
    planned: dict[str, set[str]] = {}
    for package, directory in sorted(modules.items()):
        plan = scans[package]
        own = {n for n, p in providers.items() if p.package == package}
        names = {n for n in plan.names if not is_kernel_family(n) and n not in own}
        planned[package] = names
        out_dir = directory / GENERATED / "contracts"
        out += [
            Planned(out_dir / "__init__.py", "", CODE, [problem])
            for problem in plan.problems
        ]
        out += _import_problems(package, plan, names, out_dir)
        spec = ModuleCopies(
            package,
            directory,
            dict.fromkeys(names),
            {n: p for n, p in providers.items() if p.package != package},
            stubs,
            shared_packages,
        )
        mod_items = module_files(spec)
        short = module_name(package)
        channels = {ch for ch in plan.event_channels if ch.split(".", 1)[0] != short}
        ev_dir = directory / GENERATED / "events"
        out += _event_import_problems(package, plan, channels, ev_dir)
        mod_items += module_event_files(
            package,
            directory,
            channels,
            {c: p for c, p in event_producers.items() if p.package != package},
            shared_packages,
        )
        out += _merge_planned(mod_items)
    return out, planned


def _scan_modules(
    modules: Mapping[str, Path], prefix: str, event_prefix: str | None = None
) -> tuple[list[tuple[str, StaticPlan]], list[Planned]]:
    """Each module's static scan, and a problem per file that does not parse."""
    scans: list[tuple[str, StaticPlan]] = []
    problems: list[Planned] = []
    for package, directory in sorted(modules.items()):
        try:
            scans.append(
                (package, static_plan(package, directory, {}, prefix, event_prefix))
            )
        except SyntaxError as exc:
            problems.append(
                Planned(
                    Path(exc.filename or directory),
                    "",
                    CODE,
                    [f"{exc.filename}:{exc.lineno}: {exc.msg}"],
                )
            )
    return scans, problems


def _plan_shared_events(
    scans: list[tuple[str, StaticPlan]],
    modules: Mapping[str, Path],
    source_root: Path | None,
    events_dir: Path,
    event_prefix: str,
    shared_packages: tuple[str, ...],
) -> list[Planned]:
    """Pre-composition event views for modules importing ``<shared>.events.<stem>``."""
    event_stems_at = [
        (package, stem, where)
        for package, plan in scans
        for stem, where in sorted(plan.imported_events.items())
        if stem != "__init__" and not (events_dir / f"{stem}.py").is_file()
    ]
    if not event_stems_at:
        return []
    ev_producers = importable_event_producers(source_root, modules)
    by_stem: dict[str, list[str]] = {}
    for channel in sorted(ev_producers):
        by_stem.setdefault(stem_of(channel), []).append(channel)
    out: list[Planned] = []
    planned_stems: set[str] = set()
    for package, stem, where in event_stems_at:
        found = by_stem.get(stem, [])
        if len(found) == 1:
            if stem in planned_stems:
                continue
            planned_stems.add(stem)
            producer = ev_producers[found[0]]
            try:
                text = render_event_view(
                    producer, f"{event_prefix}.{stem}", shared_packages
                )
                ev_problems: list[str] = []
            except _dto_copies.CopyError as exc:
                text, ev_problems = "", [f"{found[0]}: {exc}"]
            out.append(
                Planned(events_dir / f"{stem}.py", text, "SANDLOOM-T005", ev_problems)
            )
            continue
        problem = (
            f"{where}: {event_collision_problem(stem, found)}"
            if found
            else (
                f"{where}: {package} imports {event_prefix}.{stem}, which is "
                "not generated and no importable producer declares an event "
                "with that view name: check the channel name, install the "
                "producer's package, or drop the import"
            )
        )
        out.append(Planned(events_dir / f"{stem}.py", "", CODE, [problem]))
    return out


def plan_shared(
    modules: Mapping[str, Path],
    source_root: Path | None,
    stubs: Stubs,
    shared_dir: Path,
    shared_package: str,
    shared_packages: tuple[str, ...],
    extra: Iterable[str] = (),
) -> list[Planned]:
    """An application, before composition: the stub (and DTO copies) of every
    contract its modules import or consume that is not generated yet.

    ``modules`` is ``{package: directory}`` of the application's own modules.
    A module that imports ``<shared_package>.contracts.<stem>`` before any
    ``sandloom generate`` wrote it would crash the composition that writes it:
    the stem is mapped to the contract of an importable provider (installed, or
    a module of this application; never composed) and its stub written into
    ``shared_dir/contracts`` exactly as the composed run writes it. A stub that
    exists is left to the composed run (it checks its compatibility); a
    ``consumes`` entry and every name in ``extra`` get a stub the same way,
    when a provider is importable (a provider not importable here is the
    composition's to report: it may be a remote one). An import of a stem no
    provider declares is refused, naming the file (and, when a module of this
    application did not import, why: it may be the provider, waiting on a stub
    of its own). An import of only ``<module>_dto`` gets that module's DTO
    copies written."""
    contracts_dir = shared_dir / "contracts"
    events_dir = shared_dir / "events"
    prefix = f"{shared_package}.contracts"
    event_prefix = f"{shared_package}.events"
    scans, out = _scan_modules(modules, prefix, event_prefix)
    out += _plan_shared_events(
        scans, modules, source_root, events_dir, event_prefix, shared_packages
    )

    def missing(name: str) -> bool:
        return not (contracts_dir / f"{stem_of(name)}.py").is_file()

    imported_at = [
        (package, stem, where)
        for package, plan in scans
        for stem, where in sorted(plan.imported.items())
        if stem != "__init__" and not (contracts_dir / f"{stem}.py").is_file()
    ]
    stems_at = [t for t in imported_at if not t[1].endswith("_dto")]
    dto_at = [t for t in imported_at if t[1].endswith("_dto")]
    names_at = [
        (name, where)
        for _package, plan in scans
        for name, where in plan.names.items()
        if not is_kernel_family(name) and missing(name)
    ] + [(n, "the request") for n in extra if not is_kernel_family(n) and missing(n)]
    if not stems_at and not names_at and not dto_at:
        return out  # nothing to write: no provider is imported
    providers = importable_providers(source_root, modules)
    wanted, dto_packages, refused = _resolve_imports(
        stems_at, dto_at, providers, modules, prefix, contracts_dir
    )
    out += refused
    for name, where in names_at:
        if name in providers:  # a provider not importable here may be remote
            wanted.setdefault(name, where)
    by_package: dict[str, list[Provider]] = {}
    for name in sorted(wanted):
        by_package.setdefault(providers[name].package, []).append(providers[name])
    for package, group in sorted(by_package.items()):
        siblings = [
            p
            for p in providers.values()
            if p.package == package and p not in group and not missing(p.contract)
        ]
        out += _render_shared(
            package,
            group,
            siblings,
            stubs,
            contracts_dir,
            shared_package,
            shared_packages,
        )
    for package, stem in sorted(dto_packages.items()):
        if package in by_package:  # its DTO copies are written with its stubs
            continue
        # Only the DTO copies module: the stubs wait for the composed run.
        group = [p for p in providers.values() if p.package == package]
        planned_dto = _render_shared(
            package, [], group, stubs, contracts_dir, shared_package, shared_packages
        )
        if not planned_dto:
            planned_dto = [
                Planned(
                    contracts_dir / f"{stem}.py",
                    "",
                    CODE,
                    [
                        f"{prefix}.{stem} is imported, but no DTO copies module "
                        f"could be written for {package}: its contracts name no "
                        "DTO of their own (drop the import), or one is refused "
                        "(`sandloom generate` on the provider says which)"
                    ],
                )
            ]
        out += planned_dto
    return out


def _resolve_imports(
    stems_at: list[tuple[str, str, str]],
    dto_at: list[tuple[str, str, str]],
    providers: Mapping[str, Provider],
    modules: Mapping[str, Path],
    prefix: str,
    contracts_dir: Path,
) -> tuple[dict[str, str], dict[str, str], list[Planned]]:
    """Map each imported, not yet generated stem to the contract (or, for a
    ``<module>_dto`` stem, the provider package) that stands for it:
    ``(contract -> where, provider package -> stem, problems)``. A stem no
    importable provider answers to, or that several do, is a problem."""
    stems = _stems(providers, ())
    wanted: dict[str, str] = {}
    problems: list[Planned] = []
    unimportable = functools.cache(lambda: _unimportable_note(failed_imports(modules)))
    for package, stem, where in stems_at:
        found = stems.get(stem, [])
        if len(found) == 1:
            wanted.setdefault(found[0], where)
            continue
        problem = (
            f"{where}: {collision_problem(stem, found)}"
            if found
            else (
                f"{where}: {package} imports {prefix}.{stem}, which is not "
                "generated and no importable provider declares a contract with "
                "that stub name: check the contract's name, install the "
                "provider's package, or drop the import" + unimportable()
            )
        )
        problems.append(Planned(contracts_dir / f"{stem}.py", "", CODE, [problem]))
    dto_stems = {
        _dto_copies.dto_module_stem(module_name(p.package)): p.package
        for p in providers.values()
    }
    dto_packages: dict[str, str] = {}
    for package, stem, where in dto_at:
        provider_package = dto_stems.get(stem)
        if provider_package is None:
            message = (
                f"{where}: {package} imports {prefix}.{stem}, which is not "
                "generated and no importable provider has DTO copies under that "
                "name: check the module's name, install the provider's package, "
                "or drop the import" + unimportable()
            )
            problems.append(Planned(contracts_dir / f"{stem}.py", "", CODE, [message]))
            continue
        dto_packages.setdefault(provider_package, stem)
    return wanted, dto_packages, problems


def _unimportable_note(failed: Mapping[str, str]) -> str:
    """What to add to "no importable provider" when a module of this
    application did not import: it may be the provider, waiting on a stub that
    is not generated yet (two modules that import each other's stubs wait on
    each other)."""
    if not failed:
        return ""
    listed = "; ".join(f"{package}.contracts: {why}" for package, why in failed.items())
    return (
        f". A module of this application did not import ({listed}): if it is "
        "the provider, it imports a stub that is not generated yet, and two "
        "modules that import each other's stubs wait on each other; remove one "
        "of the imports, run `sandloom generate`, then add it back"
    )


def _render_shared(
    package: str,
    group: list[Provider],
    siblings: list[Provider],
    stubs: Stubs,
    contracts_dir: Path,
    shared_package: str,
    shared_packages: tuple[str, ...],
) -> list[Planned]:
    """The new stubs of one provider module and its DTO copies module.
    ``siblings`` are its stubs already on disk: their DTOs stay in the copies."""
    short = module_name(package)
    stem_dto = _dto_copies.dto_module_stem(short)
    resolver = _dto_copies.Resolver(
        provider_package=package,
        dto_package=f"{shared_package}.contracts.{stem_dto}",
        shared_packages=shared_packages,
    )
    everything = sorted([*group, *siblings], key=lambda p: p.contract)
    refused: list[str] = []
    for provider in everything:  # every DTO placed before any stub is final
        try:
            stub_file(provider.contract, provider, resolver, stubs)
        except _dto_copies.CopyError as exc:
            refused.append(f"{provider.contract}: {exc}")
    out = [
        Planned(
            contracts_dir / f"{stem_of(p.contract)}.py",
            "" if refused else stub_file(p.contract, p, resolver, stubs),
            "SANDLOOM-T007",
            list(refused),
        )
        for p in group
    ]
    if resolver.copied and not refused:
        try:
            text, problems = dto_file(short, resolver, everything), []
        except _dto_copies.CopyError as exc:
            text, problems = "", [str(exc)]
        out.append(
            Planned(contracts_dir / f"{stem_dto}.py", text, _dto_copies.CODE, problems)
        )
    return out


def plan_composed(
    modules: Mapping[str, Path],
    consumes: Mapping[str, Mapping[str, tuple[str, ...]]],
    planned: Mapping[str, set[str]],
    source_root: Path | None,
    stubs: Stubs,
    registry: Mapping[str, Provider] | None = None,
    shared_packages: tuple[str, ...] = (_dto_copies.KERNEL_SHARED,),
    *,
    consumes_events: Mapping[str, Iterable[str]] | None = None,
    planned_events: Mapping[str, set[str]] | None = None,
    event_producers: Mapping[str, EventProducer] | None = None,
) -> list[Planned]:
    """After composition: every file of each module's copies, expectations
    narrowed to the composed ``consumes`` (``{package: {contract:
    methods}}``); the planned set (:func:`plan_static`) must equal it."""
    providers = dict(importable_providers(source_root, modules))
    for name, provider in (registry or {}).items():
        providers.setdefault(name, provider)
    ev_producers: dict[str, EventProducer] = {}
    if consumes_events is not None and any(consumes_events.values()):
        ev_producers = dict(importable_event_producers(source_root, modules))
        for channel, producer in (event_producers or {}).items():
            ev_producers.setdefault(channel, producer)
    out: list[Planned] = []
    for package, directory in sorted(modules.items()):
        uses = {
            n: tuple(m)
            for n, m in consumes.get(package, {}).items()
            if not is_kernel_family(n)
        }
        own = {n for n, p in providers.items() if p.package == package}
        uses = {n: m for n, m in uses.items() if n not in own}
        out_dir = directory / GENERATED / "contracts"
        static = planned.get(package, set())
        for name in sorted(set(uses) ^ static):
            if name in uses:
                why = (
                    f"{package} consumes {name} (composed), but its declarations "
                    "do not name it where the generator plans copies before "
                    "composition (a route policy's contract, a computed name): "
                    + _FIX_CONSUMES.format(name=name)
                )
            else:
                why = (
                    f"{package}'s declarations name {name}, but the composed "
                    "consumes does not list it: drop the declaration"
                )
            out.append(Planned(out_dir / f"{stem_of(name)}.py", "", CODE, [why]))
        spec = ModuleCopies(
            package,
            directory,
            uses,
            {n: p for n, p in providers.items() if p.package != package},
            stubs,
            shared_packages,
        )
        files = module_files(spec)
        if consumes_events is not None:
            short = module_name(package)
            ev_uses = {
                ch
                for ch in consumes_events.get(package, ())
                if ch.split(".", 1)[0] != short
            }
            ev_static = (planned_events or {}).get(package, set())
            ev_dir = directory / GENERATED / "events"
            for channel in sorted(ev_uses ^ ev_static):
                if channel in ev_uses:
                    why = (
                        f"{package} consumes event {channel} (composed), but its "
                        "declarations do not name it in "
                        "define_module(consumes_events=[...])"
                    )
                else:
                    why = (
                        f"{package}'s declarations name event {channel}, but the "
                        "composed consumes_events does not list it: drop the "
                        "declaration"
                    )
                out.append(Planned(ev_dir / f"{stem_of(channel)}.py", "", CODE, [why]))
            files = _merge_planned(
                files
                + module_event_files(
                    package,
                    directory,
                    ev_uses,
                    {c: p for c, p in ev_producers.items() if p.package != package},
                    shared_packages,
                )
            )
        out += files + orphans(package, directory, {f.path for f in files})
    return out


def orphans(package: str, directory: Path, planned: set[Path]) -> list[Planned]:
    """The generated files in ``directory``'s ``_generated/`` that no planned
    file is any more (a contract no longer consumed): removed when the
    generator wrote them unchanged, refused when edited by hand. A file the
    generator never wrote is ``sandloom check``'s (SANDLOOM-C032)."""
    root = directory / GENERATED
    if not root.is_dir():
        return []
    out: list[Planned] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path in planned or "__pycache__" in path.parts:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        problem = _provenance.is_generated(path.name, text)
        if problem is None:
            out.append(Planned(path, "", CODE, remove=True))
        elif _written_by_generate(path.name, text):
            out.append(
                Planned(
                    path,
                    text,
                    CODE,
                    [
                        f"{package} no longer consumes the contract of this "
                        f"copy, and it was edited ({problem}): remove it"
                    ],
                )
            )
    return out


def _written_by_generate(name: str, text: str) -> bool:
    """A file the generator wrote, edited or not (its header, or an
    expectation's ``contract`` and ``generator_format`` keys)."""
    if name.endswith(EXPECTATION_SUFFIX):
        try:
            doc = json.loads(text)
        except ValueError:
            return False
        return isinstance(doc, dict) and {"contract", "generator_format"} <= set(doc)
    return text.startswith(FIRST_LINE)


__all__ = [
    "CODE",
    "EXPECTATION_FORMAT",
    "EXPECTATION_SUFFIX",
    "FIRST_LINE",
    "GENERATED",
    "GENERATOR_FORMAT",
    "EventProducer",
    "ModuleCopies",
    "Planned",
    "Provider",
    "StaticPlan",
    "Stubs",
    "collision_problem",
    "committed_contracts",
    "distribution_label",
    "dto_file",
    "event_collision_problem",
    "event_fingerprint",
    "event_producers_of",
    "expectation",
    "explain_diff",
    "importable_event_producers",
    "importable_providers",
    "is_kernel_family",
    "keep_committed",
    "keep_committed_event",
    "module_event_files",
    "module_files",
    "orphans",
    "plan_composed",
    "plan_shared",
    "plan_static",
    "read_header",
    "render_event_view",
    "static_event_plan",
    "static_plan",
    "stem_collisions",
    "stem_of",
    "stub_file",
    "verify",
    "with_provenance",
]
