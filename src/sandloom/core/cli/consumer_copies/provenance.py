"""Provenance headers, stems, and shared planning types for consumer copies."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import sandloom.core.cli.dto_copies as _dto_copies
import sandloom.core.descriptors.generated_provenance as _provenance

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


def _provider_lines(label: str, where: str) -> list[str]:
    """``provider: <label> (<where>)``; two lines (``provider``, ``class``)
    when one would pass the 88 columns a generated file keeps to."""
    line = f"provider: {label} ({where})"
    if len(line) + 2 <= _dto_copies.LINE:
        return [line]
    return [f"provider: {label}", f"class: {where}"]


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
