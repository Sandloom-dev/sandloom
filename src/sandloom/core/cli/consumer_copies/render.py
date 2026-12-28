"""Rendering of contract stubs, DTO copies, expectations, and event views."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import sandloom.core.cli.dto_copies as _dto_copies
import sandloom.core.contract_compat as _contract_compat
import sandloom.core.contract_wire as _contract_wire
import sandloom.core.descriptors.generated_provenance as _provenance
from sandloom.core.descriptors.module_names import module_name
from sandloom.core.module_api import contract_schema

from .event_views import event_collision_problem, render_event_view
from .provenance import (
    _FIX_CONSUMES,
    CODE,
    EXPECTATION_FORMAT,
    EXPECTATION_SUFFIX,
    GENERATED,
    GENERATOR_FORMAT,
    INIT,
    Planned,
    Stubs,
    _provider_lines,
    collision_problem,
    is_kernel_family,
    stem_collisions,
    stem_of,
    verify,
    with_provenance,
)
from .providers import EventProducer, Provider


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
