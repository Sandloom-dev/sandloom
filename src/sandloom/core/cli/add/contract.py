"""``sandloom add contract`` and ``sandloom add contract-use``."""

from __future__ import annotations

import ast
import importlib
import re
import sys
from pathlib import Path

from .layout import (
    _CHANNEL,
    _LINE,
    GeneratorError,
    Layout,
    _append,
    _check_name,
    _define_module_site,
    _import_requirement,
    _require_module,
    _stubs,
    _with_keyword,
    _write,
    camel,
)


def _ensure_contract_imports(source: str, path: Path) -> str:
    """Ensure ``command`` and ``contract`` are imported from ``sandloom.sdk``.

    Accepts any order, aliases-free single- or multi-line imports, or separate
    lines; merges missing names into an existing ``from sandloom.sdk import``
    line rather than failing on a rigid substring check.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise GeneratorError(f"{path} does not parse ({exc}); fix it first") from exc
    present: set[str] = set()
    target_node: ast.ImportFrom | None = None
    after = 0
    for node in tree.body:
        if not isinstance(node, ast.Import | ast.ImportFrom):
            continue
        after = node.end_lineno or node.lineno
        if (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and node.module == "sandloom.sdk"
        ):
            present.update(a.name for a in node.names if a.asname is None)
            if target_node is None and all(a.asname is None for a in node.names):
                target_node = node
    missing = [n for n in ("command", "contract") if n not in present]
    if not missing:
        return source
    lines = source.split("\n")
    if target_node is not None and target_node.end_lineno is not None:
        names = sorted({*(a.name for a in target_node.names), *missing})
        new_line = f"from sandloom.sdk import {', '.join(names)}"
        if len(new_line) > _LINE:
            inner = "".join(f"    {n},\n" for n in names)
            new_line = f"from sandloom.sdk import (\n{inner})"
        lines[target_node.lineno - 1 : target_node.end_lineno] = new_line.split("\n")
        return "\n".join(lines)
    lines[after:after] = [f"from sandloom.sdk import {', '.join(missing)}"]
    return "\n".join(lines)


def _check_contract_dto_target(directory: Path) -> Path:
    """Validate schemas.py before mutating any file (prevents orphan DTOs)."""
    path = directory / "schemas.py"
    if (directory / "schemas").is_dir():
        path = directory / "schemas" / "__init__.py"
    needed = ["from pydantic import BaseModel"]
    if path.exists():
        source = path.read_text(encoding="utf-8")
        try:
            ast.parse(source)
        except SyntaxError as exc:
            raise GeneratorError(
                f"{path} does not parse ({exc}); fix it first"
            ) from exc
        if not re.search(r"^from pydantic import [^\n]*\bBaseModel\b", source, re.M):
            raise GeneratorError(f"{path} lacks {needed}: add the import, then re-run")
    return path


def add_contract(module: str, name: str, where: Layout) -> list[Path]:
    """``sandloom add contract <m> <name>``: the provider in ``contracts.py``
    and its DTO in the module's ``schemas.py`` (the provider authors it).
    The stub and the DTO's copy in the shared DTO package are generated
    files: written at once so the scaffold boots, then refreshed by
    ``sandloom generate``, which ``sandloom add`` runs last."""
    directory = _require_module(where, module)
    _check_name(name, "the contract name")
    contract = f"{module}.{name}.v1"
    cls = camel(name)
    dto = f"{cls}Status"
    path = directory / "contracts.py"
    # Validate BOTH target files BEFORE writing either so a failure never
    # leaves an orphaned DTO class behind in schemas.py.
    _check_contract_dto_target(directory)
    updated_contracts: str | None = None
    if path.exists():
        raw = path.read_text(encoding="utf-8")
        updated_contracts = _import_dto(_ensure_contract_imports(raw, path), dto)
    created = [_contract_dto(directory, contract, dto)]
    block = f'''@contract("{contract}")
class {cls}:
    """Contract ``{contract}``: public ``async def`` methods are reads,
    ``@command`` marks a command (deduplicated by its key, a saga step)."""

    async def status(self) -> {dto}:
        return {dto}(ready=True)

    @command(idempotency_key="operation_key")
    async def record(self, amount: int, operation_key: str) -> int:
        return amount
'''
    needed = ["from sandloom.sdk import command, contract"]
    own = f"from .schemas import {dto}"
    header = (
        f'"""Contracts the {module} module provides."""\n\n{needed[0]}\n\n{own}\n\n\n'
    )
    if updated_contracts is not None:
        path.write_text(updated_contracts, encoding="utf-8")
    created.append(_append(path, block, header=header))
    _contract_bootstrap(where, module, name, contract)
    return created


def _contract_bootstrap(where: Layout, module: str, name: str, contract: str) -> None:
    """Write the new contract's stub and its DTO copies at once, rendered
    like ``sandloom generate`` renders them: code in the same scaffold (a
    saga, a caller) imports the stub, so the app must boot before
    ``sandloom generate`` (run last by ``sandloom add``) rewrites every
    generated file."""
    stubs = _stubs()
    copies = importlib.import_module("sandloom.core.cli.dto_copies")
    stem, _protocol, _ref = stubs.stub_names(contract)
    contracts_dir, contracts_package = where.generated_home(module)
    init_text = '"""Contract DTO package (generated stubs and DTO copies)."""\n'
    inits = [contracts_dir]
    if where.shared_dir is not None:
        inits.insert(0, where.shared_dir)
    else:  # the module's `_generated` package, with its own docstring
        inits.insert(0, contracts_dir.parent)
        init_text = _consumer_init()
    for directory in inits:
        init = directory / "__init__.py"
        if not init.exists():
            _write(init, init_text)
    if str(where.source_root) in sys.path:
        sys.path.remove(str(where.source_root))
    sys.path.insert(0, str(where.source_root))
    importlib.invalidate_caches()
    package = where.dotted(module)
    top = where.modules_package.split(".", 1)[0] or package.split(".", 1)[0]
    for loaded in [m for m in sys.modules if m == top or m.startswith(top + ".")]:
        del sys.modules[loaded]  # import the project's current files
    module_contracts = importlib.import_module(f"{package}.contracts")
    provider = getattr(module_contracts, camel(name))
    dto_stem = copies.dto_module_stem(module)
    resolver = copies.Resolver(
        provider_package=package,
        dto_package=f"{contracts_package}.{dto_stem}",
        shared_packages=(
            copies.KERNEL_SHARED,
            *([where.shared_package] if where.shared_package else []),
        ),
    )
    # Exactly as `sandloom generate` writes them: provenance header, final
    # layout, never the project's formatter (ADR-0013 decisions 6, 7).
    consumer = importlib.import_module("sandloom.core.cli.consumer_copies")
    label = consumer.distribution_label(package)
    group = [consumer.Provider(contract, provider, package, label)]
    for other in vars(module_contracts).values():
        if not issubclass(type(other), type):  # never touch a lazy proxy
            continue
        spec = other.__dict__.get("__sandloom_contract__")
        if spec is not None and other is not provider:
            stubs.render_stub(spec.name, other, resolver)  # its DTOs too
            group.append(consumer.Provider(spec.name, other, package, label))
    (contracts_dir / f"{stem}.py").write_text(
        consumer.stub_file(contract, group[0], resolver, stubs.STUBS),
        encoding="utf-8",
    )
    target = contracts_dir / f"{dto_stem}.py"
    if resolver.copied:
        target.write_text(consumer.dto_file(module, resolver, group), encoding="utf-8")


def _contract_dto(directory: Path, contract: str, dto: str) -> Path:
    """Append the contract's DTO to the module's ``schemas.py`` (the provider
    authors its contract DTOs; ``sandloom generate`` copies them)."""
    path = directory / "schemas.py"
    if (directory / "schemas").is_dir():
        path = directory / "schemas" / "__init__.py"
    needed = ["from pydantic import BaseModel"]
    source = path.read_text(encoding="utf-8") if path.exists() else ""
    if path.exists() and not re.search(
        r"^from pydantic import [^\n]*\bBaseModel\b", source, re.M
    ):
        raise GeneratorError(f"{path} lacks {needed}: add the import, then re-run")
    header = (
        '"""Request and response shapes (pydantic only)."""\n\n' + needed[0] + "\n\n\n"
    )
    block = f'''class {dto}(BaseModel):
    """What ``{contract}.status`` returns. A contract DTO lives in its
    provider; `sandloom generate` copies it into the shared DTO package."""

    ready: bool
'''
    return _append(path, block, header=header)


def _import_dto(source: str, dto: str) -> str:
    """``source`` importing ``dto`` from the module's schemas: added to an
    existing one-line ``from .schemas import ...``, else a new line after the
    last top-level import."""
    tree = ast.parse(source)
    lines = source.split("\n")
    after = 0
    for node in tree.body:
        if not isinstance(node, ast.Import | ast.ImportFrom):
            continue
        after = node.end_lineno or node.lineno
        if (
            isinstance(node, ast.ImportFrom)
            and node.level == 1
            and node.module == "schemas"
            and node.lineno == node.end_lineno
            and all(a.asname is None for a in node.names)
        ):
            names = sorted({a.name for a in node.names} | {dto})
            line = f"from .schemas import {', '.join(names)}"
            if len(line) > _LINE:
                inner = "".join(f"    {n},\n" for n in names)
                line = f"from .schemas import (\n{inner})"
            lines[node.lineno - 1] = line
            return "\n".join(lines)
    if any(f"import {dto}" in line for line in lines):
        return source
    lines[after:after] = [f"from .schemas import {dto}"]
    return "\n".join(lines)


def _consumer_init() -> str:
    """The ``__init__.py`` text of a module's ``_generated`` package."""
    return str(importlib.import_module("sandloom.core.cli.consumer_copies").INIT)


_REQUIREMENT_IMPORT = (
    "from sandloom.sdk.module import ContractRequirement  # sandloom: advanced contract"
)


def _requirement_name(item: ast.expr) -> str | None:
    """The contract a ``consumes=`` entry names (a string, or the first
    argument of ``ContractRequirement(...)``)."""
    if isinstance(item, ast.Call) and item.args:
        item = item.args[0]
    if isinstance(item, ast.Constant) and isinstance(item.value, str):
        return item.value
    return None


def _declare_consumes(init: Path, contract: str) -> tuple[list[Path], str | None]:
    """Declare ``contract`` in the module's ``define_module(consumes=[...])``.
    A call it cannot rewrite safely (comments inside it, a computed list) is
    left alone and the note says what to write; an entry already there is kept."""
    manual = (
        f"declare it in {init.parent.name}/__init__.py: define_module(..., "
        f'consumes=[ContractRequirement("{contract}")])'
    )
    site = _define_module_site(init)
    if site is None:
        return [], manual
    source, tree, statement, call = site
    entries: list[str] = []
    consumes = next((k for k in call.keywords if k.arg == "consumes"), None)
    if consumes is not None:
        if not isinstance(consumes.value, ast.List | ast.Tuple):
            return [], manual
        for item in consumes.value.elts:
            segment = ast.get_source_segment(source, item)
            if segment is None:
                return [], manual
            if _requirement_name(item) == contract:
                return [], None  # declared already
            entries.append(segment)
    entries.append(f'ContractRequirement("{contract}")')
    source = _with_keyword(source, statement, call, "consumes", entries)
    source = _import_requirement(
        source, tree, "ContractRequirement", _REQUIREMENT_IMPORT
    )
    init.write_text(source, encoding="utf-8")
    return [init], None


def add_contract_use(
    module: str, contract: str, where: Layout
) -> tuple[list[Path], str | None]:
    """``sandloom add contract-use <m> <contract>``: ``<m>`` consumes
    ``contract`` (a name such as ``tenancy.membership.v1``). Declares it in
    ``define_module(consumes=[ContractRequirement(...)])`` and writes the stub
    (and the DTO copies it names) from the importable provider at once, so the
    module's code can import it before any ``sandloom generate`` ran."""
    directory = _require_module(where, module)
    if not _CHANNEL.fullmatch(contract):
        raise GeneratorError(
            f"not a versioned contract name such as tenancy.membership.v1: {contract!r}"
        )
    package = where.dotted(module)
    consumer = importlib.import_module("sandloom.core.cli.consumer_copies")
    if consumer.is_kernel_family(contract):
        raise GeneratorError(
            f"{contract} is a kernel contract family: its shape is fixed by the "
            "kernel and it gets no stub; consume it with "
            "ContractRequirement alone"
        )
    modules = {
        where.dotted(d.name): d
        for d in sorted(where.modules_dir.iterdir())
        if (d / "__init__.py").is_file() and not d.name.startswith(("_", "."))
    }
    if str(where.source_root) in sys.path:
        sys.path.remove(str(where.source_root))
    sys.path.insert(0, str(where.source_root))
    importlib.invalidate_caches()
    provider = consumer.importable_providers(where.source_root, modules).get(contract)
    if provider is None:
        raise GeneratorError(
            f"no importable provider declares {contract}: install the module that "
            "provides it (it is listed by `sandloom docs contracts`), or check the "
            "name; the file was not changed"
        )
    if provider.package == package:
        raise GeneratorError(f"{module} provides {contract} itself: nothing to consume")
    created, note = _declare_consumes(directory / "__init__.py", contract)
    generated = _stubs()
    if where.shared_dir is not None and where.shared_package is not None:
        planned = consumer.plan_shared(
            modules,
            where.source_root,
            generated.STUBS,
            where.shared_dir,
            where.shared_package,
            (
                importlib.import_module("sandloom.core.cli.dto_copies").KERNEL_SHARED,
                where.shared_package,
            ),
            extra=[contract],
        )
    else:  # a tree of module packages: the module's own _generated/ home
        planned, _names = consumer.plan_static(
            {package: directory}, where.source_root, generated.STUBS
        )
    files = [
        generated.Generated(f.path, f.content, f.code, f.problems) for f in planned
    ]
    declared = bool(created)
    created += [f.path for f in files if f.stale and not f.problems]
    if generated.apply(files, write=True, shared_dir=where.shared_dir) != 0:
        raise GeneratorError(
            f"the stub of {contract} was not written (see above); "
            + (
                f"the declaration is in {directory.name}/__init__.py"
                if declared
                else "no file was changed"
            )
        )
    return created, note
