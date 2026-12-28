"""AST planning, composed verification, shared planning, and orphan detection."""

from __future__ import annotations

import ast
import functools
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import sandloom.core.cli.dto_copies as _dto_copies
import sandloom.core.descriptors.generated_provenance as _provenance
from sandloom.core.descriptors.module_names import module_name

from .event_views import event_collision_problem, render_event_view
from .provenance import (
    _FIX_CONSUMES,
    _SKIPPED_DIRS,
    CODE,
    EXPECTATION_SUFFIX,
    FIRST_LINE,
    GENERATED,
    Planned,
    Stubs,
    collision_problem,
    is_kernel_family,
    stem_of,
)
from .providers import (
    _EVENT_CHANNEL,
    EventProducer,
    Provider,
    failed_imports,
    importable_event_producers,
    importable_providers,
)
from .render import ModuleCopies, _render_shared, module_event_files, module_files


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
