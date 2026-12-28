"""The generated files: ``sandloom generate`` writes them, ``sandloom test``
checks them (Public API 1.0, spec §5.2, §5.3, §5.7, §5.8).

For every module declared with L1 discovery (``define_module`` of
``sandloom.sdk``):

- ``<module>/module.snapshot.json``: the module's declared surface, sections
  ``events`` (producer schemas), ``consumers``, ``consumes``,
  ``capabilities`` (declared or derived), ``contracts``, ``sagas`` and
  ``projections`` (``routes`` stay in ``routes.snapshot.json``
  and contract describes in ``contracts.snapshot.json`` until model E's
  route snapshot moves them here);
- in an application only, ``<shared>/events/<channel>.json``: each producer's
  schema, so views can be verified (SANDLOOM-C025); in a tree of module
  distributions a view is checked against the producer's ``module.snapshot.json``;
- in an application only, ``<shared>/contracts/<x_y_vN>.py``: the typed stub of
  each ``@contract`` provider (the Protocol and ``X_Y_VN: ContractRef[Protocol]``);
- in an application only, ``<shared>/contracts/<module>_dto.py``: the
  wire-shape copies of the provider's own DTOs its contract signatures name
  (:mod:`sandloom.core.cli.dto_copies`, SANDLOOM-C012);
- ``<module>/routes.snapshot.json``: the module's routes and their policy
  (a route that lost its authentication is incompatible, SANDLOOM-T001);
- ``<module>/contracts.snapshot.json``: the describe documents of the
  contracts it provides (a breaking change is incompatible, SANDLOOM-T004);
- in a tree of module distributions (top-level module packages),
  ``<module>/_generated/contracts/``: the stubs, DTO copies and narrowed
  expectations of the contracts the module ``consumes``, planned before
  composition (:mod:`sandloom.core.cli.consumer_copies`, ADR-0013;
  SANDLOOM-T018 when a copy cannot be generated or verified);
- ``<shared>/<file>``: each file a loaded module declares, rendered from the
  composed app's data (:mod:`sandloom.core.cli.generation_input`, SANDLOOM-T016).

Consumer files (stubs, DTO copies) carry a provenance header whose digest
covers the body, and are laid out by the generator itself, never by the
project's formatter (ADR-0013 decisions 6, 7). An application's shared
package holds copies for the union of its own modules' ``consumes`` when every
entry has a method list, else for every composed provider.

Every generated file is compared with the committed version **before
anything is written**: an incompatible change fails and nothing is written
(SANDLOOM-T005 for an event schema, SANDLOOM-T007 for a contract stub,
SANDLOOM-T004 for a contract snapshot, SANDLOOM-C012 for a DTO the generator
cannot copy, SANDLOOM-T001 for a weaker route policy, approved only by
``sandloom routes snapshot --write``). ``sandloom generate`` writes the
compatible changes; ``sandloom test`` (``--check``) never writes and fails on a
stale file: "generated files are stale: run `sandloom generate`".
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import datetime as _dt
import decimal
import importlib
import inspect
import json
import re
import sys
import types
import typing
import uuid
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import sandloom.core.cli.consumer_copies as _consumer_copies
import sandloom.core.cli.dto_copies as _dto_copies
import sandloom.core.cli.generation_input as _generation_input
import sandloom.core.cli.inspection.generation as _inspection_generation
import sandloom.core.cli.new_major as _new_major_copy
import sandloom.core.cli.route_weakening as _route_weakening
import sandloom.core.contract_compat as _contract_compat
import sandloom.core.descriptors.release_marks as _release_marks
import sandloom.core.route_snapshots as _route_snapshots
import sandloom.core.testing.settings_gate as _settings_gate
from sandloom.core.archcheck.manifest import ArchRules, load_rules
from sandloom.core.contracts.schema_compatibility import (
    schema_problems as schema_problems,
)
from sandloom.core.descriptors.module_names import module_name
from sandloom.core.infra.config import InfraConfigError
from sandloom.core.module_api import ContractMethodRuntime, contract_schema


def __getattr__(name: str) -> Any:
    if name == "load_composition_app":
        return importlib.import_module("sandloom.core.composition").load_composition_app
    if name == "run_checks":
        return importlib.import_module("sandloom.core.archcheck.runner").run_checks
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


#: File name of a module's generated surface snapshot.
MODULE_SNAPSHOT = "module.snapshot.json"
HEADER = _dto_copies.HEADER


@dataclass
class Generated:
    """One generated file: its target, content and verdict against the
    committed version."""

    path: Path
    content: str
    code: str
    problems: list[str] = field(default_factory=list)
    #: a file to delete (an orphan consumer copy, ADR-0013 decision 2; an exported
    #: event schema its composed module no longer declares)
    remove: bool = False
    #: why ``remove`` deletes it, as ``sandloom generate`` and ``--check`` say it
    reason: str = "no longer consumed"

    @property
    def current(self) -> str | None:
        return self.path.read_text(encoding="utf-8") if self.path.is_file() else None

    @property
    def stale(self) -> bool:
        if self.remove:
            return self.path.is_file()
        return self.current != self.content


# --------------------------------------------------------------------------- #
# Contract stubs
# --------------------------------------------------------------------------- #


def stub_names(contract: str) -> tuple[str, str, str]:
    """``(module file stem, Protocol name, reference constant)`` of a contract."""
    parts = contract.split(".")
    stem = "_".join(parts)
    protocol = "".join(p[:1].upper() + p[1:] for p in "_".join(parts).split("_"))
    return stem, protocol, stem.upper()


_STDLIB = frozenset(
    {"typing", "uuid", "datetime", "decimal", "collections.abc", "enum", "__future__"}
)
_LINE = 88


class _Imports:
    def __init__(self) -> None:
        self.names: dict[str, set[str]] = {}
        self.comments: dict[str, str] = {}

    def need(self, module: str, name: str, comment: str | None = None) -> str:
        """Import ``name`` from ``module``; ``comment`` trails its line."""
        self.names.setdefault(module, set()).add(name)
        if comment:
            self.comments[module] = comment
        return name

    def render(self) -> str:
        """isort order: the standard library, then everything else."""
        groups: list[list[str]] = [[], []]
        for module in sorted(self.names):
            names = ", ".join(sorted(self.names[module]))
            comment = f"  # {self.comments[module]}" if module in self.comments else ""
            line = f"from {module} import {names}{comment}"
            if len(line) > _LINE:
                inner = "".join(f"    {n},\n" for n in sorted(self.names[module]))
                line = f"from {module} import ({comment}\n{inner})"
            groups[0 if module in _STDLIB else 1].append(line)
        return "\n\n".join("\n".join(g) for g in groups if g)


def docstring(doc: str | None, indent: str) -> str | None:
    """``doc`` as a docstring at ``indent``, in ``ruff format``'s layout
    (``None`` without a docstring). The provider's own docstring, so
    ``sandloom docs <contract>`` and an editor show the semantics to callers."""
    if not doc or not doc.strip():
        return None
    text = doc.strip().replace("\\", "\\\\").replace('"""', '\\"\\"\\"')
    lines = text.splitlines()
    if len(lines) == 1:
        return f'{indent}"""{lines[0]}"""'
    body = "\n".join(f"{indent}{line}".rstrip() for line in lines[1:])
    return f'{indent}"""{lines[0]}\n{body}\n{indent}"""'


def _method(name: str, params: list[str], returns: str, doc: str | None = None) -> str:
    """One Protocol method, wrapped the way ``ruff format`` does; its body is
    the provider method's docstring when it has one (else ``...``)."""
    text = docstring(doc, "        ")
    end = ":\n" + text if text is not None else ": ..."
    flat = f"    async def {name}({', '.join(params)}) -> {returns}"
    # The signature line ends with ``:`` before a docstring body and with
    # ``: ...`` without one: only that tail counts against the line length.
    tail = ":" if text is not None else ": ..."
    if len(flat) + len(tail) <= _LINE:
        return flat + end
    middle = f"        {', '.join(params)}"
    if len(middle) <= _LINE:
        return f"    async def {name}(\n{middle}\n    ) -> {returns}{end}"
    lines = "".join(f"        {p},\n" for p in params)
    return f"    async def {name}(\n{lines}    ) -> {returns}{end}"


_SIMPLE = {
    int: "int",
    str: "str",
    float: "float",
    bool: "bool",
    bytes: "bytes",
    type(None): "None",
}
_FROM = {
    uuid.UUID: ("uuid", "UUID"),
    _dt.datetime: ("datetime", "datetime"),
    _dt.date: ("datetime", "date"),
    _dt.time: ("datetime", "time"),
    _dt.timedelta: ("datetime", "timedelta"),
    decimal.Decimal: ("decimal", "Decimal"),
}
_GENERIC = {
    list: "list",
    dict: "dict",
    tuple: "tuple",
    set: "set",
    frozenset: "frozenset",
}


def _literal(value: Any) -> str:
    """Python source of a scalar default / ``Literal`` value in ruff's style
    (double-quoted strings), so a generated file passes ``ruff format``."""
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    return repr(value)


def _render_generic(
    tp: Any, imports: _Imports, resolver: _dto_copies.Resolver | None
) -> str | None:
    """``X | Y``, ``Literal[...]``, ``list[...]``, ``collections.abc`` forms."""
    origin = typing.get_origin(tp)
    args = typing.get_args(tp)
    if origin is typing.Annotated:
        return render_annotation(args[0], imports, resolver)
    if origin in (typing.Union, types.UnionType):
        return " | ".join(render_annotation(a, imports, resolver) for a in args)
    if origin is typing.Literal:
        imports.need("typing", "Literal")
        return f"Literal[{', '.join(_literal(a) for a in args)}]"
    if origin in _GENERIC:
        inner = ", ".join(
            "..." if a is Ellipsis else render_annotation(a, imports, resolver)
            for a in args
        )
        return f"{_GENERIC[origin]}[{inner}]" if args else _GENERIC[origin]
    if origin is not None and getattr(origin, "__module__", "") == "collections.abc":
        name = imports.need("collections.abc", origin.__name__)
        inner = ", ".join(render_annotation(a, imports, resolver) for a in args)
        return f"{name}[{inner}]" if args else name
    return None


def render_annotation(
    tp: Any, imports: _Imports, resolver: _dto_copies.Resolver | None = None
) -> str:
    """Python source of a wire annotation, collecting the imports it needs.

    A DTO (pydantic model, Enum) is imported from where ``resolver`` places
    it: its generated copy for a class of the provider's own package, else
    its shared package (without a resolver: its own module)."""
    if tp in _SIMPLE:
        return _SIMPLE[tp]
    if tp in _FROM:
        module, name = _FROM[tp]
        return imports.need(module, name)
    if tp is typing.Any:
        return imports.need("typing", "Any")
    generic = _render_generic(tp, imports, resolver)
    if generic is not None:
        return generic
    if isinstance(tp, type):  # a DTO (pydantic model, Enum)
        if resolver is not None:
            module, name = resolver.place(tp, tp.__qualname__)
            return imports.need(module, name)
        return imports.need(tp.__module__, tp.__name__)
    return imports.need("typing", "Any")


def _declaration(ref: str, protocol: str, literal: str) -> str:
    """``REF: ContractRef[Protocol] = ContractRef("<contract>", Protocol)``
    wrapped the way ``ruff format`` wraps an annotated assignment: the
    value's call first (its arguments on one line, else one per line); when
    the head still overflows, the annotation's subscript too."""
    args = f"{literal}, {protocol}"
    call = (
        f"ContractRef(\n    {args}\n)"
        if len(f"    {args}") <= _LINE
        else f"ContractRef(\n    {literal},\n    {protocol},\n)"
    )
    head = f"{ref}: ContractRef[{protocol}] = "
    if len(f"{head}ContractRef({args})") <= _LINE:
        return f"{head}ContractRef({args})"
    if len(f"{head}ContractRef(") <= _LINE:
        return f"{head}{call}"
    annotation = f"{ref}: ContractRef[\n    {protocol}\n]"
    if len(f"] = ContractRef({args})") <= _LINE:
        return f"{annotation} = ContractRef({args})"
    return f"{annotation} = {call}"


#: Where a generated atom imports its evaluator and ``Account`` from: the
#: public authorization facade, marked as advanced generated code (T009).
ATOM_HOME = ("sandloom.sdk.authz", "sandloom: advanced generated code")


def _py(value: Any, indent: str) -> str:
    """A JSON value as Python source at ``indent`` (ruff's layout: inline when
    it fits the line, else one element per line with a trailing comma)."""
    if isinstance(value, dict):
        items = [
            f"{json.dumps(str(k))}: {_py(v, indent + '    ')}" for k, v in value.items()
        ]
        brackets = ("{", "}")
    elif isinstance(value, (list, tuple)):
        items = [_py(v, indent + "    ") for v in value]
        brackets = ("[", "]")
    else:
        return _literal(value)
    flat = brackets[0] + ", ".join(items) + brackets[1]
    if "\n" not in flat and len(indent) + len(flat) <= _LINE:
        return flat
    inner = "".join(f"{indent}    {item},\n" for item in items)
    return f"{brackets[0]}\n{inner}{indent}{brackets[1]}"


def _literal_block(literal: Mapping[str, Any]) -> str:
    """``__sandloom_atom__`` as a class attribute, one key per line (its
    trailing comma keeps ruff from joining it); a value that overflows its
    line is split one element per line, as ruff splits it."""
    lines: list[str] = []
    indent = "        "
    for key, value in literal.items():
        head = f"{indent}{json.dumps(key)}: "
        flat = _py(value, "")
        if "\n" not in flat and len(head) + len(flat) + 1 <= _LINE:
            lines.append(f"{head}{flat},")
        else:
            lines.append(f"{head}{_py(value, indent)},")
    body = "\n".join(lines)
    return f"    __sandloom_atom__: ClassVar[dict[str, Any]] = {{\n{body}\n    }}\n"


def _def_init(params: list[str], call: str) -> str:
    """``def __init__(...) -> None:`` and its ``super().__init__`` body."""
    head: list[str] = []
    for line in _dto_copies.fit_lines(
        f"    def __init__({', '.join(params)}) -> None:"
    ):
        stripped = line.lstrip(" ")
        if stripped.startswith("] | "):
            # A split subscript followed by ``| X``: ruff breaks before the
            # operator, at the bracket's indentation.
            indent = line[: len(line) - len(stripped)]
            head += [f"{indent}]", f"{indent}{stripped[2:]}"]
        else:
            head.append(line)
    body = _dto_copies.fit_lines(f"        super().__init__({call})")
    return "\n".join([*head, *body]) + "\n"


def atom_literal(contract: str, method: str, runtime: Any) -> dict[str, Any]:
    """The ``__sandloom_atom__`` literal of ``runtime``'s access check: what
    the generic evaluator reads (ADR-0014 decision 10)."""
    spec = runtime.access_check
    literal: dict[str, Any] = {
        "contract": contract,
        "method": method,
        "args": list(runtime.signature.parameters),
        "binds": spec["bind"],
        "tier": 3,
        "category": spec.get("category", "forbidden"),
    }
    for key in ("values", "risk", "describe"):
        if spec.get(key):
            literal[key] = spec[key]
    if isinstance(spec.get("witnesses_membership"), Mapping):
        # The membership witness (ADR-0014 decision 13); ``{}`` is a witness
        # with no own parameter, so presence decides, not truthiness.
        literal["witnesses_membership"] = dict(spec["witnesses_membership"])
    return literal


def _class_head(name: str, base: str, doc: str | None) -> str:
    text = docstring(doc, "    ")
    return f"class {name}({base}):\n" + (f"{text}\n\n" if text else "")


def _render_check(
    contract: str,
    method: str,
    runtime: Any,
    doc: str | None,
    imports: _Imports,
    resolver: _dto_copies.Resolver | None,
) -> str:
    """The typed ``ContractCheck`` subclass of one access check: the bound
    parameters leave the signature, the rest are the atom's own (a closed
    ``values`` set typed as a ``Literal``); ``org_param=`` for an organization
    bind, a required ``of=`` for an account bind."""
    spec = runtime.access_check
    binds = spec["bind"]
    kinds = {source[0] for source in binds.values()}
    home, marker = ATOM_HOME
    imports.need("typing", "Any")
    imports.need("typing", "ClassVar")
    imports.need(home, "ContractCheck", marker)
    params, passed = _own_params(runtime, imports, resolver)
    keywords: list[str] = []
    if "org" in kinds:
        default = next(b[1] for b in binds.values() if b[0] == "org")
        params += ([] if "*" in params else ["*"]) + [
            f"org_param: str | None = {_literal(default)}"
        ]
        keywords.append("org_param=org_param")
    if kinds & {"account_type", "account_id"}:
        imports.need(home, "Account", marker)
        params += ([] if "*" in params else ["*"]) + ["of: Account"]
        keywords.append("of=of")
    call = "{" + ", ".join(f"{json.dumps(p)}: {p}" for p in passed) + "}"
    return (
        _class_head(spec["name"], "ContractCheck", doc)
        + _literal_block(atom_literal(contract, method, runtime))
        + "\n"
        + _def_init(params, ", ".join([call, *keywords]))
    )


def _own_params(
    runtime: Any, imports: _Imports, resolver: _dto_copies.Resolver | None
) -> tuple[list[str], list[str]]:
    """The access check's own parameters (every unbound one, in signature
    order, a closed ``values`` set typed as a ``Literal``): the rendered
    ``__init__`` parameters from ``self`` on, and the names passed through."""
    spec = runtime.access_check
    binds = spec["bind"]
    values = spec.get("values") or {}
    params = ["self"]
    passed: list[str] = []
    for pname, param in runtime.signature.parameters.items():
        if pname in binds:
            continue
        if pname in values:
            imports.need("typing", "Literal")
            text = f"Literal[{', '.join(_literal(v) for v in values[pname])}]"
        else:
            text = render_annotation(runtime.annotations[pname], imports, resolver)
        if param.kind is param.KEYWORD_ONLY and "*" not in params:
            params.append("*")
        text = f"{pname}: {text}"
        if param.default is not param.empty:
            text += f" = {_literal(param.default)}"
        params.append(text)
        passed.append(pname)
    return params, passed


def _render_claim(
    spec: Mapping[str, Any], otherwise: dict[str, Any], imports: _Imports
) -> str:
    """The typed ``ClaimFactCheck`` subclass an owner's fact names
    (``access_check(..., claim=fact)``): ``statuses=`` typed as a ``Literal``
    of the declared statuses, ``claim_key=`` of the declared keys (ADR-0014
    decision 11), ``of=`` required."""
    home, marker = ATOM_HOME
    for name in ("Any", "ClassVar", "Literal"):
        imports.need("typing", name)
    imports.need(home, "ClaimFactCheck", marker)
    imports.need(home, "Account", marker)
    literal: dict[str, Any] = {
        "fact": spec["fact"],
        "owner": spec["owner"],
        "claim_key": spec["claim_key"],
        "claim_keys": list(spec["claim_keys"]),
        "statuses": list(spec["statuses"]),
        "tier": 1,
        "category": spec["category"],
        # The owner's declaration for its primary claim proven absent; a
        # spec without one (an older owner) declares "unknown".
        "absent_claim": spec.get("absent_claim") or "unknown",
    }
    if spec.get("describe"):
        literal["describe"] = spec["describe"]
    literal["otherwise"] = otherwise
    keys = ", ".join(_literal(k) for k in spec["claim_keys"])
    statuses = (
        f"frozenset[Literal[{', '.join(_literal(s) for s in spec['statuses'])}]]"
        if spec["statuses"]
        else "frozenset[str]"
    )
    doc = (
        f"The owner's claim ``{spec['claim_key']}`` under its provenance (zero\n"
        "I/O) for ``Account.user()``; for an organization account the live check\n"
        f"``{otherwise['contract']}.{otherwise['method']}``. Fact\n"
        f"``{spec['fact']}`` of ``{spec['owner']}``: indeterminate 501 when that\n"
        "module is neither loaded nor bound."
    )
    params = [
        "self",
        f"statuses: {statuses} | None = None",
        "*",
        "of: Account",
        f"claim_key: Literal[{keys}] = {_literal(spec['claim_key'])}",
    ]
    return (
        _class_head(spec["name"], "ClaimFactCheck", doc)
        + _literal_block(literal)
        + "\n"
        + _def_init(params, "statuses, of=of, claim_key=claim_key")
    )


def _render_claim_read(
    spec: Mapping[str, Any],
    otherwise: dict[str, Any],
    runtime: Any,
    imports: _Imports,
    resolver: _dto_copies.Resolver | None,
) -> str:
    """The typed ``ClaimReadCheck`` subclass a ``claim_atom`` declares: the
    access check's own parameters, ``of=`` required, ``claim_key=`` typed as
    a ``Literal`` of the declared keys (ADR-0014 decision 15)."""
    home, marker = ATOM_HOME
    for name in ("Any", "ClassVar", "Literal"):
        imports.need("typing", name)
    imports.need(home, "ClaimReadCheck", marker)
    imports.need(home, "Account", marker)
    literal: dict[str, Any] = {
        "read": spec["read"],
        "claim_key": spec["claim_key"],
        "claim_keys": list(spec["claim_keys"]),
        "entry": spec["entry"],
    }
    if spec.get("below"):
        literal["below"] = spec["below"]
    literal["tier"] = 1
    literal["category"] = spec["category"]
    if spec.get("describe"):
        literal["describe"] = spec["describe"]
    literal["otherwise"] = otherwise
    entry = f"the entry named by ``{spec['entry']}``"
    test = (
        f"``{spec['below']}`` must be strictly below\n{entry}"
        if spec.get("below")
        else f"{entry} must be\n``True``"
    )
    doc = (
        f"Reads the claim ``{spec['claim_key']}`` for ``Account.user()`` with "
        f"zero I/O:\n{test}. An organization account asks the live check\n"
        f"``{otherwise['contract']}.{otherwise['method']}`` with the same\n"
        "parameters."
    )
    params, passed = _own_params(runtime, imports, resolver)
    keys = ", ".join(_literal(k) for k in spec["claim_keys"])
    params += [
        *([] if "*" in params else ["*"]),
        "of: Account",
        f"claim_key: Literal[{keys}] = {_literal(spec['claim_key'])}",
    ]
    call = "{" + ", ".join(f"{json.dumps(p)}: {p}" for p in passed) + "}"
    return (
        _class_head(spec["name"], "ClaimReadCheck", doc)
        + _literal_block(literal)
        + "\n"
        + _def_init(params, f"{call}, of=of, claim_key=claim_key")
    )


def _render_atoms(
    contract: str,
    provider: Any,
    imports: _Imports,
    resolver: _dto_copies.Resolver | None,
) -> list[str]:
    """The generated atoms of ``provider``'s access checks, by method name,
    then the claim atoms they name."""
    atoms: list[str] = []
    claims: list[tuple[dict[str, Any], dict[str, Any], Any]] = []
    for name, runtime in sorted(contract_schema(provider).methods.items()):
        if runtime.access_check is None:
            continue
        method = getattr(provider, name, None)
        doc = inspect.getdoc(method) if method is not None else None
        atoms.append(_render_check(contract, name, runtime, doc, imports, resolver))
        claim = runtime.access_check.get("claim")
        if isinstance(claim, dict):
            claims.append((claim, atom_literal(contract, name, runtime), runtime))
    for claim, otherwise, runtime in sorted(claims, key=lambda c: str(c[0]["name"])):
        if "read" in claim:
            atoms.append(
                _render_claim_read(claim, otherwise, runtime, imports, resolver)
            )
        else:
            atoms.append(_render_claim(claim, otherwise, imports))
    return atoms


def args_name(protocol: str, method: str) -> str:
    """``PaymentsChargesV1ChargeArgs``: the name of a command's argument
    ``TypedDict`` (the Protocol name, the method in PascalCase, ``Args``), so
    a new contract version gets new names."""
    parts = method.split("_")
    return protocol + "".join(p[:1].upper() + p[1:] for p in parts) + "Args"


def _render_args(
    protocol: str,
    name: str,
    runtime: ContractMethodRuntime,
    imports: _Imports,
    resolver: _dto_copies.Resolver | None,
) -> str:
    """The ``TypedDict`` of command ``name``'s arguments: the signature
    without the idempotency parameter (the saga injects the key at runtime
    and refuses one in a step's ``args``), a default as ``NotRequired``. It is
    what a saga step's ``args`` function returns, so mypy checks the keys and
    their types against the provider's signature; a dict at runtime."""
    imports.need("typing", "TypedDict")
    key = runtime.idempotency_key
    fields: list[str] = []
    for pname, param in runtime.signature.parameters.items():
        if pname == key:
            continue
        text = render_annotation(runtime.annotations[pname], imports, resolver)
        if param.default is not param.empty:
            text = f"{imports.need('typing', 'NotRequired')}[{text}]"
        fields.extend(_dto_copies.fit_lines(f"    {pname}: {text}"))
    doc = docstring(f"Arguments of ``{name}``, without ``{key}``.", "    ")
    declaration = f"class {args_name(protocol, name)}(TypedDict):"
    if len(declaration) > _LINE:
        # ruff format puts the one base on its own line, without a comma.
        declaration = declaration.replace("(TypedDict):", "(\n    TypedDict\n):")
    head = f"{declaration}\n{doc}\n"
    return head + ("\n" + "\n".join(fields) + "\n" if fields else "")


def _render_args_types(
    contract: str,
    protocol: str,
    methods: Mapping[str, ContractMethodRuntime],
    reserved: Collection[str],
    imports: _Imports,
    resolver: _dto_copies.Resolver | None,
) -> list[str]:
    """One argument ``TypedDict`` per command of the contract, by method name.
    Two commands (or a command and the Protocol, an atom or an imported DTO)
    that map to one name get no class: the second would silently replace the
    first, or shadow the DTO a signature names. A one-line comment stands in
    its place (:func:`_clash_comment`); the Protocol method and the rest of the
    stub are still generated, and a saga's ``args`` for it stays a ``Mapping``."""
    clashes = _args_clashes(protocol, methods, reserved)
    out: list[str] = []
    for name, runtime in sorted(methods.items()):
        if runtime.kind != "command":
            continue
        if name in clashes:
            out.append(
                _clash_comment(contract, name, args_name(protocol, name), clashes[name])
            )
            continue
        out.append(_render_args(protocol, name, runtime, imports, resolver))
    return out


def _args_clashes(
    protocol: str,
    methods: Mapping[str, ContractMethodRuntime],
    reserved: Collection[str],
) -> dict[str, str]:
    """``{command: what its argument class name clashes with}``: the other
    command (every command of a shared name, none is preferred) or another name
    of the stub (the Protocol, an atom, an imported DTO)."""
    by_class: dict[str, list[str]] = {}
    for name, runtime in sorted(methods.items()):
        if runtime.kind == "command":
            by_class.setdefault(args_name(protocol, name), []).append(name)
    out: dict[str, str] = {}
    for cls, names in by_class.items():
        for name in names:
            others = [n for n in names if n != name]
            if others:
                out[name] = f"method {others[0]}"
            elif cls in reserved:
                out[name] = "another name of this stub"
    return out


_CLASH = re.compile(
    r"^# no (\w+) for (\w+): clashes with (.+?); rename the method in a new major "
    r"\(sandloom generate --new-major ([\w.]+)\)$",
    re.M,
)


def _clash_comment(contract: str, method: str, cls: str, other: str) -> str:
    return (
        f"# no {cls} for {method}: clashes with {other}; rename the method in a "
        f"new major (sandloom generate --new-major {contract})\n"
    )


def args_clash_warnings(stub: str) -> list[str]:
    """The ``warning:`` lines of a stub's argument classes that were skipped
    (one per class: a pair of commands is named once)."""
    seen: set[str] = set()
    out: list[str] = []
    for cls, method, other, contract in _CLASH.findall(stub):
        if cls in seen:
            continue
        seen.add(cls)
        out.append(
            f"warning: contract {contract}: no {cls} for {method}: clashes with "
            f"{other}; its saga args stay a Mapping. Rename the method in a new "
            f"major (sandloom generate --new-major {contract})"
        )
    return out


def render_stub(
    contract: str, provider: Any, resolver: _dto_copies.Resolver | None = None
) -> str:
    """The generated stub of contract ``contract`` provided by ``provider``
    (its DTOs imported from where ``resolver`` places them), followed by the
    argument ``TypedDict`` of each of its commands and the typed atoms of its
    access checks (ADR-0014 decision 8)."""
    _stem, protocol, ref = stub_names(contract)
    imports = _Imports()
    imports.need("typing", "Protocol")
    home, marker = _dto_copies.contract_refs_home()
    imports.need(home, "ContractRef", marker)
    methods = []
    documented = False
    schema_methods = contract_schema(provider).methods
    for name, runtime in sorted(schema_methods.items()):
        params = ["self"]
        for pname, param in runtime.signature.parameters.items():
            annotation = runtime.annotations[pname]
            text = f"{pname}: {render_annotation(annotation, imports, resolver)}"
            if param.kind is param.KEYWORD_ONLY and "*" not in params:
                params.append("*")
            if param.default is not param.empty:
                text += f" = {_literal(param.default)}"
            params.append(text)
        method = getattr(provider, name, None)
        doc = inspect.getdoc(method) if method is not None else None
        documented = documented or bool(doc and doc.strip())
        methods.append(
            _method(
                name, params, render_annotation(runtime.returns, imports, resolver), doc
            )
        )
    own = provider.__dict__.get("__doc__")
    class_doc = docstring(inspect.cleandoc(own) if own else None, "    ")
    # A documented method is a multi-line block: ruff format separates them.
    separator = "\n\n" if documented else "\n"
    body = separator.join(methods)
    if class_doc is not None:
        body = f"{class_doc}\n\n{body}" if methods else class_doc
    body = body or "    pass"
    declaration = _declaration(ref, protocol, json.dumps(contract))
    atoms = _render_atoms(contract, provider, imports, resolver)
    atom_classes = [
        c for atom in atoms for c in re.findall(r"^class (\w+)", atom, re.M)
    ]
    imported = [n for names in imports.names.values() for n in names]
    arg_types = _render_args_types(
        contract,
        protocol,
        schema_methods,
        [protocol, *atom_classes, *imported],
        imports,
        resolver,
    )
    tail = "".join(f"\n\n{block}" for block in [*arg_types, *atoms])
    return (
        f'{HEADER}"""Contract ``{contract}``: the typed stub callers import.\n\n'
        f"Generated from ``{provider.__module__}.{provider.__qualname__}``.\n"
        f'"""\n\n'
        "from __future__ import annotations\n\n"
        f"{imports.render()}\n\n\n"
        f"class {protocol}(Protocol):\n{body}\n\n\n"
        f"{declaration}\n{tail}"
    )


def _stub_methods(source: str) -> dict[str, str]:
    """``{method: signature text}`` of the Protocol in a committed stub."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    out: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, ast.AsyncFunctionDef):
                    args = ast.unparse(item.args)
                    returns = ast.unparse(item.returns) if item.returns else ""
                    out[item.name] = f"({args}) -> {returns}"
    return out


def stub_problems(old: str | None, new: str) -> list[str]:
    """Incompatible differences of a regenerated stub (a removed or changed
    method); an added method is compatible."""
    if old is None:
        return []
    before, after = _stub_methods(old), _stub_methods(new)
    problems = []
    for name, signature in before.items():
        if name not in after:
            problems.append(f"method {name!r} was removed")
        elif after[name] != signature:
            problems.append(f"method {name!r} changed: {signature} -> {after[name]}")
    return problems


#: The stub renderer as :mod:`sandloom.core.cli.consumer_copies` uses it.
STUBS = _consumer_copies.Stubs(render_stub, stub_problems)


# --------------------------------------------------------------------------- #
# Planning
# --------------------------------------------------------------------------- #


def route_problems(old: str | None, new: Mapping[str, Any]) -> list[str]:
    """A route policy that became weaker (spec §5.8, G-ROUTE-04): see
    :mod:`sandloom.core.cli.route_weakening` for every kind. ``sandloom test`` never
    writes one; ``sandloom routes snapshot --write`` is the explicit approval."""
    return _route_weakening.weakenings(old, new)


def _dump(doc: Any) -> str:
    return json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _module_dir(module: str) -> Path | None:
    imported = importlib.import_module(module)
    file = getattr(imported, "__file__", None)
    return Path(file).parent if file else None


def is_l1(module: str) -> bool:
    """``module`` declares itself with L1 discovery (``sandloom.sdk.define_module``)."""
    register = getattr(importlib.import_module(module), "register", None)
    return bool(getattr(register, "sandloom_l1", False))


def _record_settings(
    doc: dict[str, Any], module: str, path: Path, records: Iterable[Any]
) -> None:
    """Add the module's declared settings to its snapshot ``doc`` (ADR-0015
    decision 5-6): each env name with its tier, and which unprefixed names the
    snapshot grandfathers (``settings_gate.settings_section``). ``records``:
    the composed application's validated module settings. A module that
    declares none gets no ``settings`` key."""
    model = next((r.model for r in records if r.package == module), None)
    if model is None:
        return
    try:
        previous = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous = None
    doc[_settings_gate.SNAPSHOT_KEY] = _settings_gate.settings_section(
        model, module_name(module), previous
    )


def module_surface(entry: Any) -> dict[str, Any]:
    """The ``module.snapshot.json`` document of one module manifest entry.

    A token issuer's document also records its ``issuer`` declaration
    (``refresh_sessions``: whether it holds refresh sessions an emergency
    block must end; ADR-0012 decision 5). Other modules carry no such key.
    ``capabilities`` are the infrastructure needs the load preflight checks,
    declared or derived from the module's code (SANDLOOM-C033).
    """
    surface: dict[str, Any] = {
        "format": 1,
        "module": entry.name,
        "events": {
            e.channel: dict(e.schema or {})
            for e in entry.events
            if e.role == "producer"
        },
        "consumers": [
            {
                "name": c.name,
                "channel": c.channel,
                "durable": c.durable,
                "required": c.required,
                "dead_letter": c.dead_letter,
                "database": c.database,
                "group": c.group,
                "start_from": c.start_from,
                "bind_tenant_from": c.bind_tenant_from,
            }
            for c in entry.consumers
        ],
        "consumes": [
            {"name": u.name, "required": u.required, "methods": list(u.methods)}
            for u in entry.contracts_consumed
        ],
        "capabilities": [
            {
                "capability": c.capability,
                "instance": c.instance,
                "version": c.version,
                "features": list(c.features),
                "required": c.required,
            }
            for c in getattr(entry, "capabilities", ())
        ],
        "contracts": [
            {"name": c.name, "database": c.database, "methods": list(c.methods)}
            for c in entry.contracts_provided
        ],
        "sagas": [{"name": s.name, "version": s.version} for s in entry.sagas],
        "projections": [
            {"name": p.name, "source_channels": list(p.source_channels)}
            for p in entry.projections
        ],
    }
    if getattr(entry, "issues_tokens", False):
        surface["issuer"] = {
            "refresh_sessions": bool(getattr(entry, "refresh_sessions", True))
        }
    return surface


def _contract_snapshot(
    module: str,
    contracts: Mapping[str, Any],
    *,
    release: bool = False,
    drafts: Collection[str] = (),
) -> Generated | None:
    """``contracts.snapshot.json`` of an L1 module; a breaking change of a
    released contract (``contract_compat``) is incompatible (SANDLOOM-T004).
    A contract with no released mark in an existing file is a draft: it
    changes freely (ADR-0017); a file written fresh records every contract as
    released; ``release`` marks every contract released, ``drafts`` names the
    ones written as drafts (``--draft``)."""
    doc = contracts.get(module)
    path = _contract_compat.snapshot_path(module)
    if doc is None or path is None:
        return None
    current = path.read_text(encoding="utf-8") if path.is_file() else None
    try:
        marked, released = _contract_compat.marked_snapshot(
            doc, current, release=release, drafts=drafts
        )
    except _release_marks.ReleaseMarkError as exc:
        return Generated(path, current or "", "SANDLOOM-T004", [str(exc)])
    item = Generated(path, _contract_compat.render_snapshot(marked), "SANDLOOM-T004")
    for name, expected in released.items():
        report = _contract_compat.compare_contract(
            name, expected, doc["contracts"].get(name)
        )
        item.problems += report.errors
    return item


def _module_snapshots(
    app: Any,
    module: str,
    contracts: Mapping[str, Any],
    *,
    release: bool = False,
    drafts: Collection[str] = (),
) -> list[Generated]:
    """The route and contract snapshots of a module this project owns."""
    out: list[Generated] = []
    routes_path = _route_snapshots.snapshot_path(module)
    if routes_path is not None:
        routes_doc = _route_snapshots.module_route_snapshots(app, [module])[module]
        routes = Generated(
            routes_path,
            _route_snapshots.render_snapshot(routes_doc),
            "SANDLOOM-T001",
        )
        routes.problems = route_problems(routes.current, routes_doc)
        out.append(routes)
    snapshot_of_contracts = _contract_snapshot(
        module, contracts, release=release, drafts=drafts
    )
    if snapshot_of_contracts is not None:
        out.append(snapshot_of_contracts)
    return out


def _owned(directory: Path, source_root: Path | None) -> bool:
    """The module's files belong to this project (not an installed package)."""
    if source_root is None:
        return True
    try:
        directory.resolve().relative_to(source_root.resolve())
    except ValueError:
        return False
    return True


def _shared_packages(facade: Any, shared_package: str | None) -> tuple[str, ...]:
    """Packages whose DTOs a stub references as they are (never copied)."""
    settings = getattr(facade, "settings", None)
    extra = tuple(getattr(settings, "contract_dto_packages", ()) or ())
    own = (shared_package,) if shared_package else ()
    return (_dto_copies.KERNEL_SHARED, *own, *extra)


def _contract_files(
    entry: Any,
    facade: Any,
    shared_dir: Path,
    shared_package: str,
    shared_packages: tuple[str, ...],
    format_dto: Callable[[str, Path], str] | None = None,
    *,
    wanted: set[str] | None = None,
) -> list[Generated]:
    """The stubs of the contracts ``entry`` provides (only those in
    ``wanted`` when given) and, when their signatures name the provider's
    own DTOs, the module's generated DTO copies (one ``<module>_dto.py``,
    so two contracts share one class), each under its provenance header."""
    short = module_name(entry.name)
    label = _consumer_copies.distribution_label(entry.name)
    providers: list[_consumer_copies.Provider] = []
    stem_dto = _dto_copies.dto_module_stem(short)
    dto_path = shared_dir / "contracts" / f"{stem_dto}.py"
    resolver = _dto_copies.Resolver(
        provider_package=entry.name,
        dto_package=f"{shared_package}.contracts.{stem_dto}",
        shared_packages=shared_packages,
    )
    out: list[Generated] = []
    refused: list[str] = []
    pending_stubs: list[tuple[Generated, str, Any]] = []
    for provided in entry.contracts_provided:
        impl = facade.service_registry.try_get(provided.name)
        impl = getattr(impl, "contract_impl", impl)
        if impl is None or not hasattr(impl, "__sandloom_contract__"):
            continue
        if wanted is not None and provided.name not in wanted:
            continue
        stem, _protocol, _ref = stub_names(provided.name)
        path = shared_dir / "contracts" / f"{stem}.py"
        provider = _consumer_copies.Provider(provided.name, impl, entry.name, label)
        providers.append(provider)
        try:
            content = _consumer_copies.stub_file(
                provided.name, provider, resolver, STUBS
            )
        except _dto_copies.CopyError as exc:
            refused.append(f"{provided.name}: {exc}")
            continue
        stub = Generated(path, content, "SANDLOOM-T007")
        stub.problems = stub_problems(stub.current, stub.content)
        out.append(stub)
        pending_stubs.append((stub, provided.name, provider))
    if resolver.copied or refused:
        try:
            text = _consumer_copies.dto_file(short, resolver, providers)
            if format_dto is not None:
                text = format_dto(text, dto_path)
        except _dto_copies.CopyError as exc:
            refused.append(str(exc))
            text = ""
        copies = Generated(dto_path, text, _dto_copies.CODE)
        copies.problems = refused
        out.append(copies)
        # All contracts and nested/default DTOs are now known, so every stub
        # uses the same final names as the shared DTO module.
        if not refused:
            for stub, name, provider in pending_stubs:
                stub.content = _consumer_copies.stub_file(
                    name, provider, resolver, STUBS
                )
                stub.problems = stub_problems(stub.current, stub.content)
    return out


def _declared_files(app: Any, shared_dir: Path) -> list[Generated]:
    """The files the loaded modules declare (the console's manifest among them).
    Only a process that composes every module can write them."""
    out = []
    for path, content, problems in _generation_input.planned(app, shared_dir):
        item = Generated(path, content, "SANDLOOM-T016")
        item.problems += problems
        out.append(item)
    return out


def _selected(entry: Any, modules: Iterable[str] | None) -> bool:
    if modules is None:
        return True
    wanted = set(modules)
    return entry.name in wanted or module_name(entry.name) in wanted


def _event_stem_collisions(manifest: Any, shared_dir: Path | None) -> list[Generated]:
    """Two producer event channels of an application mapping to one view file."""
    if shared_dir is None:
        return []
    channels = [
        e.channel
        for entry in manifest.modules
        if is_l1(entry.name)
        for e in entry.events
        if e.role == "producer"
    ]
    return [
        Generated(
            shared_dir / "events" / f"{stem}.py",
            "",
            "SANDLOOM-T005",
            [_consumer_copies.event_collision_problem(stem, names)],
        )
        for stem, names in sorted(_consumer_copies.stem_collisions(channels).items())
    ]


def _event_view_files(
    entry: Any,
    channels: Iterable[str],
    shared_dir: Path,
    shared_package: str,
    shared_packages: tuple[str, ...],
    collided: Collection[str],
) -> list[Generated]:
    """Generated ``role="view"`` event classes in ``<shared>/events/<stem>.py``
    for every producer ``Event`` class of ``entry`` (ADR-0013 amendment)."""
    producers = _consumer_copies.event_producers_of(entry.name)
    out: list[Generated] = []
    for channel in sorted(channels):
        if channel in collided:
            continue
        producer = producers.get(channel)
        if producer is None:
            continue
        stem = _consumer_copies.stem_of(channel)
        path = shared_dir / "events" / f"{stem}.py"
        try:
            text = _consumer_copies.render_event_view(
                producer,
                f"{shared_package}.events.{stem}",
                shared_packages,
            )
            problems: list[str] = []
        except _dto_copies.CopyError as exc:
            text, problems = "", [f"{channel}: {exc}"]
        out.append(Generated(path, text, "SANDLOOM-T005", problems))
    return out


def _stem_collisions(facade: Any, shared_dir: Path | None) -> list[Generated]:
    """Two contracts of an application mapping to one stub file (refused)."""
    if shared_dir is None:
        return []
    return [
        Generated(
            shared_dir / "contracts" / f"{stem}.py",
            "",
            "SANDLOOM-T007",
            [_consumer_copies.collision_problem(stem, names)],
        )
        for stem, names in sorted(
            _consumer_copies.stem_collisions(facade.service_registry.list()).items()
        )
    ]


def _exported_state(
    channel: str, committed: str | None
) -> tuple[dict[str, Any] | None, int, list[str]]:
    """``(the schema this application exported earlier, its revision, the
    problems of its mark)``: ``None`` and ``0`` for no file."""
    previous = json.loads(committed) if committed else None
    try:
        mark = _release_marks.exported_mark(previous, where=f"{channel}.json")
    except _release_marks.ReleaseMarkError as exc:
        return previous, 0, [f"{channel}: {exc}"]
    return previous, mark or 0, []


def _installed_event_file(
    channel: str,
    file: Generated,
    schema: Mapping[str, Any],
    package_mark: int,
) -> None:
    """An installed producer's event, as this application exports it. Its
    events count as published whatever the package marks (ADR-0017): the
    schema this application exported earlier is always compared (T005), and
    the mark written never goes below that file's, the package's, or ``1``."""
    previous, mark, problems = _exported_state(channel, file.current)
    file.problems += problems
    if previous is not None and not problems:
        file.problems += [
            f"{channel}: {p}"
            for p in schema_problems(_release_marks.without_mark(previous), schema)
        ]
    file.content = _dump(
        _release_marks.with_mark(
            schema, max(mark, package_mark, _release_marks.FIRST_REVISION)
        )
    )


def _event_files(
    doc: dict[str, Any],
    path: Path,
    shared_dir: Path | None,
    *,
    owned: bool,
    release: bool,
    drafts: Collection[str] = (),
) -> tuple[Generated, list[Generated]]:
    """A module's snapshot with the verdict on its events, and the exported
    schema file of each event (none without a shared directory).

    ``doc`` gets its ``released`` map. An event that an existing snapshot does
    not mark is a draft: it is rewritten freely, with nothing to compare; a
    snapshot written fresh records every event as released, and ``drafts``
    names the events written as drafts. An installed package's marks are its
    own (it ships its snapshot): ``release`` and ``drafts`` move only an owned
    module's, and the events of an installed package are always compared with
    this application's exported copy (:func:`_installed_event_file`). The
    returned snapshot of an installed module is never written: it only carries
    the problems of the package's own marks."""
    committed = path.read_text(encoding="utf-8") if path.is_file() else None
    old_doc = json.loads(committed) if committed else None
    before = (old_doc or {}).get("events") or {}
    problems: list[str] = []
    try:
        released = _release_marks.old_marks(old_doc, before, where=MODULE_SNAPSHOT)
        marks = (
            _release_marks.next_marks(
                released,
                before,
                doc["events"],
                release=release,
                fresh=old_doc is None,
                drafts=drafts,
            )
            if owned
            else released
        )
    except _release_marks.ReleaseMarkError as exc:
        problems.append(str(exc))
        released = marks = {}
    doc[_release_marks.RELEASED] = marks
    if owned:
        snapshot = Generated(path, _dump(doc), "SANDLOOM-T005", problems)
    else:
        snapshot = Generated(
            path,
            committed or "",
            "SANDLOOM-T005",
            [f"{doc['module']}: {p}" for p in problems],
        )
    exported: list[Generated] = []
    for channel, schema in doc["events"].items():
        if owned:
            previous = before.get(channel) if channel in released else None
            snapshot.problems += [
                f"{channel}: {p}" for p in schema_problems(previous, schema)
            ]
        if shared_dir is None:
            continue
        file = Generated(
            shared_dir / "events" / f"{channel}.json",
            _dump(_release_marks.with_mark(schema, marks.get(channel, 0))),
            "SANDLOOM-T005",
        )
        if not owned:
            _installed_event_file(channel, file, schema, marks.get(channel, 0))
        exported.append(file)
    return snapshot, exported


def plan(
    app: Any,
    shared_dir: Path | None,
    source_root: Path | None = None,
    *,
    shared_package: str | None = None,
    modules: Iterable[str] | None = None,
    format_dto: Callable[[str, Path], str] | None = None,
    consumed_only: bool = False,
    release: bool = False,
    drafts: Collection[str] = (),
) -> list[Generated]:
    """Every generated file of the app's L1 modules, with its verdict.

    A contract or event that an existing snapshot file does not mark released
    is a draft: it changes freely. A snapshot file written fresh records every
    entry as released. ``release`` (``sandloom release``) marks every contract
    and event of the modules this project owns released; ``drafts``
    (``generate --draft``: contract names, channels, or a module's name for
    all of its own) are written as drafts instead (ADR-0017).

    The application's consumer side (contract stubs, DTO copies, exported
    event schemas) is generated for every composed module into ``shared_dir``
    (the package ``shared_package``); a tree of top-level module packages has
    none (``shared_dir`` is ``None``: each module's copies are planned by
    :mod:`sandloom.core.cli.consumer_copies`, the kernel ships no generated
    stub or DTO copy, ADR-0013). The module side (``module.snapshot.json``, route
    and contract snapshots) only for modules under ``source_root``: an
    installed module package ships its own. ``modules`` (names or import
    paths) keeps those modules' files only. DTO modules are rendered in
    their final layout (``format_dto``, a test seam, post-processes one).
    ``consumed_only`` (an application): the shared package holds copies for
    the union of the owned modules' ``consumes`` when every entry lists its
    methods (ADR-0013 decision 2), else for every composed provider."""
    manifest = app.state.app_manifest
    facade = app.state.core
    contracts = _contract_compat.module_snapshots(facade)
    shared_packages = _shared_packages(facade, shared_package)
    out = _stem_collisions(facade, shared_dir) + _event_stem_collisions(
        manifest, shared_dir
    )
    collided_events = {
        ch
        for names in _consumer_copies.stem_collisions(
            e.channel
            for entry in manifest.modules
            if is_l1(entry.name)
            for e in entry.events
            if e.role == "producer"
        ).values()
        for ch in names
    }
    wanted = _consumed_union(manifest, source_root) if consumed_only else None
    exporting: set[str] = set()
    for entry in manifest.modules:
        if not is_l1(entry.name) or not _selected(entry, modules):
            continue
        directory = _module_dir(entry.name)
        if directory is None:
            continue
        exporting.add(module_name(entry.name))
        owned = _owned(directory, source_root)
        doc = module_surface(entry)
        _record_settings(
            doc,
            entry.name,
            directory / MODULE_SNAPSHOT,
            facade.module_settings.records(),
        )
        snapshot, exported = _event_files(
            doc,
            directory / MODULE_SNAPSHOT,
            shared_dir,
            owned=owned,
            release=release,
            drafts=_drafted(drafts, entry.name, doc["events"]),
        )
        out += exported
        if owned or snapshot.problems:
            out.append(snapshot)
        if owned:
            out += _module_snapshots(
                app,
                entry.name,
                contracts,
                release=release,
                drafts=_drafted(
                    drafts,
                    entry.name,
                    contracts.get(entry.name, {}).get("contracts", {}),
                ),
            )
        if shared_dir is not None and shared_package is not None:
            out += _event_view_files(
                entry,
                doc["events"],
                shared_dir,
                shared_package,
                shared_packages,
                collided_events,
            )
            out += _contract_files(
                entry,
                facade,
                shared_dir,
                shared_package,
                shared_packages,
                format_dto,
                wanted=wanted,
            )
    if modules is None and shared_dir is not None:
        out += _declared_files(app, shared_dir)
        out += _orphan_event_schemas(shared_dir, {item.path for item in out}, exporting)
    return out


#: A declared event channel (``sandloom.sdk._decl.events._CHANNEL``, which the
#: kernel may not import; ``test_event_channel_patterns_agree`` pins the copy).
#: An exported schema is ``<channel>.json``.
_EVENT_CHANNEL = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+\.v[1-9][0-9]*$")


def _orphan_event_schemas(
    shared_dir: Path, planned: Collection[Path], exporting: Collection[str]
) -> list[Generated]:
    """The exported event schemas a composed module no longer produces (an
    event removed or renamed): ``<shared>/events/<channel>.json`` that the plan
    does not write, for a channel whose first segment names a module in
    ``exporting``. ``sandloom generate`` deletes them and ``--check`` reports
    them stale, as an orphan consumer copy is.

    Only the full channel set of a module in ``exporting`` is known, so the
    schema of a module this process did not compose (a ``SANDLOOM_MODULES``
    subset, an optional module that did not load, a module deleted whole) is
    never an orphan. A file whose name is not a channel (any other JSON kept
    in ``events/``) is never one either. A plan of named modules never calls
    this."""
    events = shared_dir / "events"
    if not events.is_dir():
        return []
    out = [
        Generated(
            path,
            "",
            "SANDLOOM-T005",
            remove=True,
            reason=f"{path.stem.split('.', 1)[0]} no longer declares this channel",
        )
        for path in sorted(events.glob("*.json"))
        if path not in planned
        and _EVENT_CHANNEL.fullmatch(path.stem)
        and path.stem.split(".", 1)[0] in exporting
    ]
    for path in sorted(events.glob("*.py")):
        if path in planned or path.name == "__init__.py":
            continue
        try:
            meta, _ = _consumer_copies.read_header(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError):
            continue
        channel = meta.get("event", "")
        owner = channel.split(".", 1)[0]
        if _EVENT_CHANNEL.fullmatch(channel) and owner in exporting:
            out.append(
                Generated(
                    path,
                    "",
                    "SANDLOOM-T005",
                    remove=True,
                    reason=f"{owner} no longer declares this channel",
                )
            )
    return out


def _drafted(drafts: Collection[str], module: str, names: Iterable[str]) -> set[str]:
    """The entries among ``names`` (a module's contracts or channels) that
    ``--draft`` names: each alone, or all of them by the module's name or
    import path."""
    if module in drafts or module_name(module) in drafts:
        return set(names)
    return set(names) & set(drafts)


def unknown_drafts(app: Any, drafts: Collection[str]) -> list[str]:
    """The ``--draft`` names that are no composed module, contract or event."""
    known: set[str] = set()
    snapshots = _contract_compat.module_snapshots(app.state.core)
    for entry in app.state.app_manifest.modules:
        known |= {entry.name, module_name(entry.name)}
        known |= {e.channel for e in entry.events if e.role == "producer"}
        known |= set(snapshots.get(entry.name, {}).get("contracts", {}))
    return sorted(set(drafts) - known)


def _consumed_union(manifest: Any, source_root: Path | None) -> set[str] | None:
    """The contracts the application's own modules consume, or ``None``
    when one entry has no method list (a call the generator could not
    resolve: the per-provider copies stay until ``consumes=`` states it)."""
    union: set[str] = set()
    for entry in manifest.modules:
        directory = _module_dir(entry.name) if is_l1(entry.name) else None
        if directory is None or not _owned(directory, source_root):
            continue
        for use in entry.contracts_consumed:
            if _consumer_copies.is_kernel_family(use.name):
                continue
            if not use.methods:
                return None
            union.add(use.name)
    return union


def _distribution_modules(rules: Any) -> dict[str, Path]:
    """``{package: directory}`` of the module distributions of a tree of
    top-level module packages (none in an application)."""
    if not rules.top_level_modules:
        return {}
    return {
        rules.module_package(name): rules.modules_path / name
        for name in rules.business_modules()
    }


def _application_stubs(rules: Any) -> list[_consumer_copies.Planned]:
    """An application's stubs a module imports or consumes before any
    ``sandloom generate`` wrote them (planned before composition, from the
    modules' ASTs and the importable providers: ADR-0013 decision 2, the
    application layout). None in a tree of top-level module packages."""
    shared_dir, shared_package = rules.shared_dir, rules.shared_dto_package
    if rules.top_level_modules or shared_dir is None or shared_package is None:
        return []
    modules = {
        rules.module_package(name): rules.modules_path / name
        for name in rules.business_modules()
    }
    return _consumer_copies.plan_shared(
        modules,
        rules.source_root,
        STUBS,
        shared_dir,
        shared_package,
        (_dto_copies.KERNEL_SHARED, shared_package),
    )


def _consumer_plan(
    app: Any,
    rules: Any,
    planned: dict[str, set[str]],
    modules: Iterable[str] | None,
    planned_events: dict[str, set[str]] | None = None,
) -> list[Generated]:
    """The module distributions' copies after composition: expectations
    narrowed to the composed ``consumes``, which must equal the planned set."""
    tree = _distribution_modules(rules)
    consumes: dict[str, dict[str, tuple[str, ...]]] = {}
    consumes_events: dict[str, tuple[str, ...]] = {}
    for entry in app.state.app_manifest.modules:
        if entry.name in tree and _selected(entry, modules):
            consumes[entry.name] = {
                u.name: tuple(u.methods) for u in entry.contracts_consumed
            }
            reg = getattr(sys.modules.get(entry.name), "register", None)
            consumes_events[entry.name] = tuple(
                getattr(reg, "sandloom_consumes_events", ()) or ()
            )
    selected = {p: d for p, d in tree.items() if p in consumes}
    registry = {}
    facade = app.state.core
    for name in facade.service_registry.list():
        impl = facade.service_registry.try_get(name)
        impl = getattr(impl, "contract_impl", impl)
        owner = facade.contract_owner(name)
        if impl is not None and owner and hasattr(impl, "__sandloom_contract__"):
            label = _consumer_copies.distribution_label(owner)
            registry[name] = _consumer_copies.Provider(name, impl, owner, label)
    files = _consumer_copies.plan_composed(
        selected,
        consumes,
        planned,
        rules.source_root,
        STUBS,
        registry,
        consumes_events=consumes_events,
        planned_events=planned_events,
    )
    return [Generated(f.path, f.content, f.code, f.problems, f.remove) for f in files]


def _ensure_package(directory: Path, shared_dir: Path | None) -> None:
    """``__init__.py`` in the shared package and its ``contracts``/``events``
    packages."""
    for package in (directory,) if shared_dir is None else (shared_dir, directory):
        init = package / "__init__.py"
        if package.is_dir() and not init.exists():
            doc = (
                '"""Generated event views (`sandloom generate`): never edit."""\n'
                if package.name == "events"
                else '"""Contract DTO package (generated stubs and DTO copies)."""\n'
            )
            init.write_text(doc, encoding="utf-8")


#: The fix printed per incompatible-change code.
_FIXES = {
    "SANDLOOM-T016": "fix the declaration of the module named above",
    "SANDLOOM-T001": "a weaker route policy is written only once approved: review "
    "it, then run `sandloom routes snapshot --write` (the snapshot diff records the "
    "approval)",
    "SANDLOOM-T004": "a breaking change of a released contract is a new major: "
    "restore .vN as released, run `sandloom generate --new-major <name>` (it "
    "copies it to .v(N+1) beside it), then edit the copy",
    "SANDLOOM-T005": "a breaking change of a released event is a new major: "
    "restore .vN as released, run `sandloom generate --new-major <name>` (it "
    "copies it to .v(N+1) beside it), then edit the copy",
    "SANDLOOM-T007": "a breaking contract change is a new version (.v2)",
    "SANDLOOM-T018": "install the provider as a development dependency or commit "
    "its generated copy, and state each consumed contract's methods in "
    "define_module(consumes=[...]) where a call cannot be resolved",
    "SANDLOOM-C012": "keep every contract DTO in the closed set of wire shapes, "
    "defined at module level in the provider's own package",
}
#: What a stale generated file asks for.
STALE = "generated files are stale: run `sandloom generate`"


def _shown(path: Path, root: Path | None) -> str:
    if root is not None:
        try:
            return str(path.resolve().relative_to(root.resolve()))
        except ValueError:
            pass
    return str(path)


def _report_broken(broken: list[Generated], root: Path | None) -> None:
    for item in broken:
        for problem in item.problems:
            print(
                f"{_shown(item.path, root)}: error[{item.code}]: incompatible "
                f"change: {problem}"
            )
    for code in sorted({f.code for f in broken}):
        print(
            f"fix: {_FIXES.get(code, _FIXES['SANDLOOM-T005'])}; sandloom explain {code}"
        )


def _why_stale(item: Generated) -> str:
    if item.remove:
        return f"(orphan: {item.reason})"
    state = "missing" if item.current is None else "differs"
    return f"({state}){_consumer_copies.explain_diff(item.current, item.content)}"


def _write(item: Generated, shared_dir: Path | None) -> None:
    item.path.parent.mkdir(parents=True, exist_ok=True)
    if item.path.suffix == ".py":
        _ensure_package(item.path.parent, shared_dir)
    if item.path.name == "inspection.json" and item.path.parent.name == ".sandloom":
        _inspection_generation.publish_index(item.path, item.content)
    else:
        item.path.write_text(item.content, encoding="utf-8")


def apply(
    files: Iterable[Generated],
    *,
    write: bool,
    shared_dir: Path | None,
    root: Path | None = None,
) -> int:
    """Fail on an incompatible change, writing nothing; then write the stale
    files (``write``: ``sandloom generate``) or fail listing them
    (``sandloom test``)."""
    files = list(files)
    broken = [f for f in files if f.problems]
    if broken:
        _report_broken(broken, root)
        if write:
            print("sandloom generate: nothing was written")
        return 1
    stale = [f for f in files if f.stale]
    if not write:
        if stale:
            print(f"{STALE} ({len(stale)} file(s)):")
        for item in stale:
            print(f"  {_shown(item.path, root)} [{item.code}] {_why_stale(item)}")
        return 1 if stale else 0
    for item in stale:
        if item.remove:
            item.path.unlink()
            print(f"removed {_shown(item.path, root)} ({item.reason})")
        else:
            _write(item, shared_dir)
            print(f"wrote {_shown(item.path, root)}")
    return 0


def _module_directory(rules: Any, short: str) -> Path | None:
    """The package directory of module ``short`` (the first segment of a
    contract or channel name): the directory of that name in an application,
    ``src/sandloom_tenancy`` for ``tenancy`` in a tree of top-level packages."""
    for directory_name in rules.business_modules():
        if short in (
            directory_name,
            module_name(rules.module_package(directory_name)),
        ):
            return Path(rules.modules_path / directory_name)
    return None


def _new_major(rules: Any, name: str) -> int:
    """``--new-major``: copy a released contract or event to its next major in
    the module's source (before the app loads, so the copy is composed)."""
    short = name.split(".", 1)[0]
    directory = _module_directory(rules, short)
    if directory is None:
        print(f"sandloom generate: no module {short!r} for {name}")
        return 2
    try:
        written = _new_major_copy.new_major(directory, name)
    except _new_major_copy.NewMajorError as exc:
        print(f"sandloom generate: {exc}")
        return 2
    for path in written:
        print(f"wrote {_shown(path, rules.root)} ({name} copied to its next major)")
    return 0


def _unknown_modules(app: Any, names: list[str]) -> list[str]:
    """The names no composed module answers to (a name or an import path)."""
    known = {
        name
        for entry in app.state.app_manifest.modules
        for name in (entry.name, module_name(entry.name))
    }
    return sorted(set(names) - known)


def _unknown_names(app: Any, modules: list[str], drafts: list[str]) -> str | None:
    """Why the names given to the run cannot be served, else ``None``."""
    unknown = _unknown_modules(app, modules)
    if unknown:
        return f"no composed module named {', '.join(unknown)}"
    ghosts = unknown_drafts(app, drafts)
    if ghosts:
        return f"--draft names no module, contract or event: {', '.join(ghosts)}"
    return None


def _capture_pre(
    items: Iterable[Generated], shared_dir: Path | None
) -> tuple[dict[Path, bytes | None], list[Path]]:
    """Snapshot files and missing parent directories touched by pre-generation
    so a failed composition/validation leaves the working tree clean."""
    saved: dict[Path, bytes | None] = {}
    created_dirs: list[Path] = []
    for item in items:
        if not item.stale:
            continue
        parent = item.path.parent
        ancestor = parent
        missing: list[Path] = []
        while not ancestor.exists():
            missing.append(ancestor)
            ancestor = ancestor.parent
        for directory in reversed(missing):
            if directory not in created_dirs:
                created_dirs.append(directory)
        if item.path not in saved:
            saved[item.path] = item.path.read_bytes() if item.path.is_file() else None
        if not item.remove and item.path.suffix == ".py":
            for package in (parent,) if shared_dir is None else (shared_dir, parent):
                init = package / "__init__.py"
                if init not in saved and not init.exists():
                    saved[init] = None
    return saved, created_dirs


def _restore_pre(
    snapshot: tuple[dict[Path, bytes | None], list[Path]] | None,
) -> None:
    if snapshot is None:
        return
    saved, created_dirs = snapshot
    for path, content in saved.items():
        if content is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
    for directory in reversed(created_dirs):
        with contextlib.suppress(OSError):
            directory.rmdir()


def _load_validated_app(
    rules: ArchRules,
    pre_stale: list[Generated],
    *,
    write_pre: bool,
    modules: list[str],
    drafts: list[str],
) -> tuple[Any, bool] | None:
    """Write ``pre_stale`` for composition (ADR-0013 decision 2), boot the
    app and validate requested names; roll back ``pre_stale`` on any refusal
    or exception so failed runs leave the tree clean."""
    pre_snapshot: tuple[dict[Path, bytes | None], list[Path]] | None = None
    if write_pre and pre_stale:
        pre_snapshot = _capture_pre(pre_stale, rules.shared_dir)
        for item in pre_stale:
            if item.remove:
                item.path.unlink()
            else:
                _write(item, rules.shared_dir)
        importlib.invalidate_caches()  # the loader must see the new files
    try:
        app = sys.modules[__name__].load_composition_app(project_root=rules.root)
    except InfraConfigError as exc:
        # The composition cannot be built from this INFRA (an instance that
        # names a url and no driver, the composition selecting none): a
        # configuration to fix, not a crash.
        _restore_pre(pre_snapshot)
        importlib.invalidate_caches()
        print(f"sandloom generate: the composition cannot be built: {exc}")
        return None
    except BaseException:
        _restore_pre(pre_snapshot)
        importlib.invalidate_caches()
        raise
    refusal = _unknown_names(app, modules, drafts)
    if refusal:
        _restore_pre(pre_snapshot)
        importlib.invalidate_caches()
        print(f"sandloom generate: {refusal}")
        return None
    if pre_snapshot is not None:
        for item in pre_stale:
            if item.remove:
                print(f"removed {_shown(item.path, rules.root)} ({item.reason})")
            else:
                print(f"wrote {_shown(item.path, rules.root)}")
    return app, pre_snapshot is not None


def _after_new_major(code: int, name: str | None) -> int:
    """``--new-major`` copied ``name`` before the checks ran: when they refuse,
    say that the copy stays in the source and what comes next."""
    if code and name:
        print(
            f"sandloom generate: {name} was copied to "
            f"{_new_major_copy.next_major_name(name)} in the source; the "
            f"generated files are written once {name} is restored as "
            "released (the message above says what differs), then run "
            "`sandloom generate`"
        )
    return code


def main(argv: list[str] | None = None) -> int:
    """``sandloom generate [module ...]`` (writes) and the ``generated files``
    step of ``sandloom test`` (``--check``: never writes)."""
    parser = argparse.ArgumentParser(
        prog="sandloom generate",
        description="Write every generated file (module, route and contract "
        "snapshots, contract stubs, DTO copies, exported event schemas) after "
        "the compatibility checks; --check only compares (sandloom test)",
    )
    parser.add_argument(
        "modules", nargs="*", help="only these modules' files (default: every module)"
    )
    parser.add_argument("--check", action="store_true", help="never write")
    parser.add_argument(
        "--release",
        action="store_true",
        help="also mark every contract and event of this project released "
        "(what `sandloom release` runs; ADR-0017)",
    )
    parser.add_argument(
        "--new-major",
        metavar="NAME",
        help="copy the released contract or event NAME (m.x.v1) to the next "
        "major (m.x.v2) beside it, then generate",
    )
    parser.add_argument(
        "--draft",
        action="append",
        default=[],
        metavar="NAME",
        help="write the contract or event NAME, or every one of module NAME, "
        "as a draft (never compared with a release; ADR-0017): for what you "
        "know was never released, written into the snapshot files; refused "
        "for a released one. Repeatable",
    )
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    if args.check and (args.release or args.new_major or args.draft):
        print(
            "sandloom generate: --release, --draft and --new-major write; drop --check"
        )
        return 2
    rules = load_rules(args.root / "architecture_rules.yml")
    if str(rules.source_root) not in sys.path:
        sys.path.insert(0, str(rules.source_root))
    if args.new_major:
        status = _new_major(rules, args.new_major)
        if status:
            return status
        importlib.invalidate_caches()  # the loader must see the new class
    before = _inspection_generation.capture(rules)
    tree = _distribution_modules(rules)
    if args.modules:
        tree = {
            p: d
            for p, d in tree.items()
            if p in args.modules or module_name(p) in args.modules
        }
    early, planned = _consumer_copies.plan_static(tree, rules.source_root, STUBS)
    planned_events = _consumer_copies.static_event_plan(tree, rules.source_root)
    early += _application_stubs(rules)
    pre = [Generated(f.path, f.content, f.code, f.problems) for f in early]
    if any(f.problems for f in pre) or (args.check and any(f.stale for f in pre)):
        return apply(
            pre, write=not args.check, shared_dir=rules.shared_dir, root=rules.root
        )
    loaded = _load_validated_app(
        rules,
        [f for f in pre if f.stale],
        write_pre=not args.check,
        modules=args.modules,
        drafts=args.draft,
    )
    if loaded is None:
        return 2
    app, wrote_pre = loaded
    if wrote_pre:
        before = _inspection_generation.capture(rules)
    consumed_only = not rules.top_level_modules
    files = plan(
        app,
        rules.shared_dir,
        rules.source_root,
        shared_package=rules.shared_dto_package,
        modules=args.modules or None,
        # A named provider can publish its first stub before any caller exists.
        consumed_only=consumed_only and not args.modules,
        release=args.release,
        drafts=args.draft,
    ) + _consumer_plan(app, rules, planned, args.modules or None, planned_events)
    code = _inspection_generation.finish(
        rules=rules,
        app=app,
        selected=files,
        modules=args.modules,
        check=args.check,
        before=before,
        plan_all=lambda: (
            plan(
                app,
                rules.shared_dir,
                rules.source_root,
                shared_package=rules.shared_dto_package,
                consumed_only=consumed_only,
                release=args.release,
                drafts=args.draft,
            )
            + _consumer_plan(app, rules, planned, None, planned_events)
        ),
        make_file=Generated,
        apply_files=apply,
    )
    _warn_view_compat(rules, generated_ok=code == 0 and not args.check)
    _warn_args_clashes(files, generated_ok=code == 0)
    return _after_new_major(code, args.new_major)


def _warn_args_clashes(files: Iterable[Generated], *, generated_ok: bool) -> None:
    """After a successful run (``--check`` included), print each command whose
    argument class a stub skipped for a name clash, once per contract and class
    however many consumers hold the stub. Never changes the exit status."""
    if not generated_ok:
        return
    printed: set[str] = set()
    for file in files:
        if file.path.suffix != ".py":
            continue
        for line in args_clash_warnings(file.content):
            if line not in printed:
                printed.add(line)
                print(line, file=sys.stderr)


def _warn_view_compat(rules: ArchRules, *, generated_ok: bool) -> None:
    """After a successful write, print each consumer view that no longer matches
    its producer's event (SANDLOOM-C025, an error of ``sandloom check``) as a
    warning: a producer's field change shows up while the producer is edited, not
    at the next check. Never changes the exit status of ``sandloom generate``."""
    if not generated_ok:
        return
    for violation in sys.modules[__name__].run_checks(
        rules, only=["event-view-compat"]
    ):
        if violation.severity == "error":
            print(
                f"warning: {violation.location(rules.root)}: {violation.message} "
                f"({violation.code}; `sandloom check` fails on it)",
                file=sys.stderr,
            )


__all__ = [
    "HEADER",
    "MODULE_SNAPSHOT",
    "STALE",
    "STUBS",
    "Generated",
    "apply",
    "is_l1",
    "main",
    "module_surface",
    "plan",
    "render_annotation",
    "render_stub",
    "schema_problems",
    "stub_names",
    "stub_problems",
]
