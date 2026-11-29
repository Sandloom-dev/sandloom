"""Pure AST analyzers behind the Sandloom architecture rules.

Every function here takes a file path (plus the namespace it is judged in) and
returns human-readable violation lines (``"Line N: ..."``). They import nothing
from the framework, so both the framework's own architecture tests and
``sandloom check`` (an application's CI gate) run the SAME analyzers — the
framework's strictness is the application's strictness.

Namespace parameters default to the framework tree (``sandloom``); an application
passes its own modules package (e.g. ``helpdesk.modules``) and model roots.
"""

from __future__ import annotations

import ast
import functools
import re
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# --------------------------------------------------------------------------- #
# Shared helpers
# --------------------------------------------------------------------------- #

#: FastAPI HTTP method decorator names.
HTTP_METHODS = frozenset(
    {"get", "post", "put", "delete", "patch", "options", "head", "trace", "websocket"}
)

#: Directory / file names that mark a module's API (presentation) layer.
API_DIR_HINTS = frozenset({"api", "routers", "routes", "endpoints", "presentation"})
API_FILE_HINTS = frozenset({"api.py", "router.py", "routes.py"})


@functools.lru_cache(maxsize=4096)
def _parse_cached(path: str, _mtime_ns: int, _size: int) -> tuple[str, ast.AST]:
    source = Path(path).read_text(encoding="utf-8")
    return source, ast.parse(source, filename=path)


def _parsed(file_path: Path) -> tuple[str, ast.AST]:
    """``(source, tree)`` of a file, parsed once per run.

    ``sandloom check`` runs a dozen analyzers over every module file; the cache key
    includes the file's mtime and size, so an edited file is re-parsed. The
    returned tree is shared — analyzers only read it.
    """
    st = file_path.stat()
    return _parse_cached(str(file_path), st.st_mtime_ns, st.st_size)


def read_source(file_path: Path) -> str:
    return _parsed(file_path)[0]


def parse_file(file_path: Path) -> ast.AST:
    return _parsed(file_path)[1]


def _const_str(node: ast.AST | None) -> str | None:
    """A string the analyzer can prove statically (literal, ``+`` or f-string)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _const_str(node.left), _const_str(node.right)
        return left + right if left is not None and right is not None else None
    if isinstance(node, ast.JoinedStr):
        parts = [_const_str(v) for v in node.values]
        return "".join(p for p in parts if p is not None) if None not in parts else None
    return None


def _is_getattr(func: ast.AST, builtins_aliases: set[str]) -> bool:
    return (isinstance(func, ast.Name) and func.id == "getattr") or (
        isinstance(func, ast.Attribute)
        and func.attr == "getattr"
        and isinstance(func.value, ast.Name)
        and func.value.id in builtins_aliases
    )


def _reflective_attr_names(tree: ast.AST) -> list[tuple[int, ast.AST | None, str]]:  # noqa: C901
    """``(line, target, attr)`` of attributes reached by name, not by dot.

    ``getattr(obj, "x")`` / ``builtins.getattr(obj, "x")`` (target ``obj``) and
    ``operator.attrgetter("x")`` / ``attrgetter("a.x")`` (target ``None``; one
    entry per dotted segment) — the reflective spellings of ``obj.x``.
    """
    builtins_aliases = {"builtins"}
    operator_aliases = {"operator"}
    attrgetters = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "builtins":
                    builtins_aliases.add(alias.asname or "builtins")
                elif alias.name == "operator":
                    operator_aliases.add(alias.asname or "operator")
        elif isinstance(node, ast.ImportFrom) and node.module == "operator":
            for alias in node.names:
                if alias.name == "attrgetter":
                    attrgetters.add(alias.asname or "attrgetter")
    out: list[tuple[int, ast.AST | None, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if _is_getattr(func, builtins_aliases) and len(node.args) >= 2:
            attr = _const_str(node.args[1])
            if attr is not None:
                out.append((node.lineno, node.args[0], attr))
        elif (isinstance(func, ast.Name) and func.id in attrgetters) or (
            isinstance(func, ast.Attribute)
            and func.attr == "attrgetter"
            and isinstance(func.value, ast.Name)
            and func.value.id in operator_aliases
        ):
            for arg in node.args:
                dotted = _const_str(arg)
                for attr in (dotted or "").split("."):
                    if attr:
                        out.append((node.lineno, None, attr))  # noqa: PERF401 - cold path (startup / diagnostics)
    return out


def _dynamic_import_callables(tree: ast.AST) -> tuple[set[str], set[str]]:  # noqa: C901
    """``(module_aliases, function_names)`` that perform a dynamic import.

    ``module_aliases`` name the ``importlib`` / ``builtins`` modules (so
    ``<alias>.import_module`` / ``<alias>.__import__`` import); ``function_names``
    are bare names bound to ``importlib.import_module`` or ``__import__``
    (``from importlib import import_module as im``, ``im = il.import_module``).
    """
    modules = {"importlib", "builtins"}
    functions = {"__import__"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in ("importlib", "builtins"):
                    modules.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            for alias in node.names:
                if (node.module, alias.name) in (
                    ("importlib", "import_module"),
                    ("builtins", "__import__"),
                ):
                    functions.add(alias.asname or alias.name)
    # One level of plain re-binding: ``imp = importlib.import_module``.
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
            if not isinstance(target, ast.Name):
                continue
            if (isinstance(value, ast.Name) and value.id in functions) or (
                isinstance(value, ast.Attribute)
                and value.attr in ("import_module", "__import__")
                and isinstance(value.value, ast.Name)
                and value.value.id in modules
            ):
                functions.add(target.id)
    return modules, functions


def _dynamic_import_target(
    node: ast.Call, modules: set[str], functions: set[str]
) -> tuple[str, str] | None:
    """``(label, module)`` when ``node`` is a dynamic import with a statically
    known module name, else ``None``."""
    func = node.func
    if isinstance(func, ast.Name) and func.id in functions:
        label = func.id
    elif (
        isinstance(func, ast.Attribute)
        and func.attr in ("import_module", "__import__")
        and isinstance(func.value, ast.Name)
        and func.value.id in modules
    ):
        label = f"{func.value.id}.{func.attr}"
    else:
        return None
    kwargs = {k.arg: k.value for k in node.keywords if k.arg}
    name = _const_str(node.args[0] if node.args else kwargs.get("name"))
    if not name:
        return None
    if name.startswith("."):
        package = _const_str(
            node.args[1] if len(node.args) > 1 else kwargs.get("package")
        )
        level = len(name) - len(name.lstrip("."))
        resolved = (
            resolve_relative(package.split("."), level, name[level:] or None)
            if package
            else None
        )
        if resolved is None:
            return None
        # resolve_relative treats ``package`` as the importing module's
        # package: ``import_module(".x", "a.b")`` is ``a.b.x``.
        name = resolved
    return label, name


def dynamic_imports(tree: ast.AST) -> list[tuple[int, str, str]]:
    """``(line, module, call text)`` of each constant-string dynamic import.

    Covers ``importlib.import_module`` and ``__import__`` under any alias
    (``import importlib as il``, ``from importlib import import_module as im``,
    ``builtins.__import__``, a re-bound name) with a statically known module
    name (literal, constant concatenation, constant f-string). A relative
    ``import_module(".x", "pkg")`` is resolved against a constant package.
    """
    modules, functions = _dynamic_import_callables(tree)
    out: list[tuple[int, str, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            target = _dynamic_import_target(node, modules, functions)
            if target is not None:
                label, name = target
                out.append((node.lineno, name, f"{label}('{name}')"))
    return out


def _root_name_and_attrs(expr: ast.AST) -> tuple[str | None, list[str]]:
    """Return ``(root_name, attrs)`` for attribute chains like ``x.y.z``."""
    attrs: list[str] = []
    cur = expr
    while isinstance(cur, ast.Attribute):
        attrs.append(cur.attr)
        cur = cur.value
    root = cur.id if isinstance(cur, ast.Name) else None
    attrs.reverse()
    return root, attrs


def is_endpoint_decorator(dec: ast.AST) -> bool:
    """Detect ``@router.get`` / ``@app.post`` / ``@api_router.put(...)``."""
    target = dec.func if isinstance(dec, ast.Call) else dec
    root, attrs = _root_name_and_attrs(target)
    if not attrs or attrs[-1] not in HTTP_METHODS:
        return False
    if isinstance(root, str) and any(
        k in root.lower() for k in ("router", "app", "api")
    ):
        return True
    return any("router" in a.lower() for a in attrs)


def endpoint_method(dec: ast.AST) -> str | None:
    target = dec.func if isinstance(dec, ast.Call) else dec
    _root, attrs = _root_name_and_attrs(target)
    if not attrs:
        return None
    return attrs[-1] if attrs[-1] in HTTP_METHODS else None


def has_any_endpoint(tree: ast.AST) -> bool:
    return any(
        isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and any(is_endpoint_decorator(d) for d in node.decorator_list)
        for node in ast.walk(tree)
    )


def _package_relative_dirs(path: Path) -> tuple[str, ...]:
    """Directories between the top of ``path``'s package chain and the file.

    Without an explicit module root the API layer is judged only inside the
    file's own package (directories carrying ``__init__.py``), never by an
    unrelated ancestor such as ``/srv/api/`` or ``~/routes/``. A file outside
    any package (an analyzer fixture) is judged by its parent directory.
    """
    dirs: list[str] = []
    cur = path.parent
    while (cur / "__init__.py").exists() and cur.parent != cur:
        dirs.append(cur.name)
        cur = cur.parent
    if not dirs:
        return (path.parent.name,)
    return tuple(reversed(dirs))


def is_api_file(path: Path, module_root: Path | None = None) -> bool:
    """``path`` belongs to a module's API (presentation) layer.

    Judged on the path RELATIVE to ``module_root`` (the business module's
    package directory) — an ``api`` component above the module (a checkout in
    ``/srv/api/``) must not exempt every file from the rule. Without a module
    root the file's own package chain is used.
    """
    if module_root is not None:
        try:
            dirs: tuple[str, ...] = path.relative_to(module_root).parts[:-1]
        except ValueError:
            dirs = _package_relative_dirs(path)
    else:
        dirs = _package_relative_dirs(path)
    return bool(set(dirs) & API_DIR_HINTS) or path.name in API_FILE_HINTS


# --------------------------------------------------------------------------- #
# 1. Module boundaries: no cross-business-module imports (every spelling)
# --------------------------------------------------------------------------- #


def find_cross_module_imports(
    file_path: Path,
    current_module: str,
    business_modules: Iterable[str],
    *,
    modules_package: str = "sandloom",
) -> list[str]:
    """Imports of a SIBLING business module (static, dynamic or reflective).

    ``modules_package`` is the dotted package holding the business modules
    (``sandloom`` for the framework, ``<app>.modules`` for an application).
    Catches ``import``/``from`` (absolute and relative), ``__import__``,
    ``importlib.import_module``, ``getattr(pkg, "mod")``, ``sys.modules`` reads
    and membership tests, and attribute access through an alias of the package.
    """
    tree = parse_file(file_path)
    scan = _CrossModuleScan(
        current_module,
        set(business_modules),
        modules_package,
        package=_file_package(file_path, current_module, modules_package),
    )
    scan.bind_aliases(tree)

    # importlib.import_module / __import__ under any alias (shared helper).
    for line, name, text in dynamic_imports(tree):
        if scan.target_of(name):
            scan.found.append(f"Line {line}: {text}")

    for node in ast.walk(tree):
        visit = _CROSS_MODULE_VISITORS.get(type(node))
        if visit is not None:
            visit(scan, node)
    return scan.found


def _file_package(
    file_path: Path, current_module: str, modules_package: str
) -> list[str]:
    """Dotted package of ``file_path`` (the package a relative import resolves in).

    Located from the module's directory (``.../<modules_package>/<module>/``);
    a file outside such a tree (an analyzer fixture) counts as sitting in the
    module's root package.
    """
    root = [*_package_parts(modules_package), current_module]
    parts = file_path.resolve().parts
    leaf = modules_package.split(".")[-1]
    for i in range(len(parts) - 1):
        # A top-level module package (``modules_package`` empty) has no
        # parent package directory to anchor on: the module's own does.
        if parts[i] == current_module and i > 0 and (not leaf or parts[i - 1] == leaf):
            inner = list(parts[i + 1 : -1])
            return [*root, *inner]
    return root


def _package_parts(package: str) -> list[str]:
    """``"a.b"`` -> ``["a", "b"]``; the top level (``""``) -> ``[]``."""
    return package.split(".") if package else []


class _CrossModuleScan:
    """State of one :func:`find_cross_module_imports` run, one visitor per node type."""

    def __init__(
        self,
        current_module: str,
        modules: set[str],
        modules_package: str,
        *,
        package: list[str] | None = None,
    ) -> None:
        self.current_module = current_module
        self.modules = modules
        self.modules_package = modules_package
        #: The file's own package: relative imports resolve against it.
        self.package = package or [*_package_parts(modules_package), current_module]
        # Top-level module packages: every dotted name is a candidate.
        self.prefix = modules_package + "." if modules_package else ""
        # Names bound to the modules package (``import sandloom`` / ``import sandloom as
        # p``).
        self.root_aliases: dict[str, str] = {}
        self.sys_aliases: set[str] = set()
        self.found: list[str] = []

    def target_of(self, dotted: str) -> str | None:
        if not dotted or not dotted.startswith(self.prefix):
            return None
        top = dotted[len(self.prefix) :].split(".")[0]
        return top if top != self.current_module and top in self.modules else None

    def sibling(self, name: str) -> bool:
        top = name.split(".")[0]
        return top != self.current_module and top in self.modules

    def bind_aliases(self, tree: ast.AST) -> None:
        modules_package = self.modules_package
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if modules_package and alias.name == modules_package:
                        if alias.asname:
                            self.root_aliases[alias.asname] = modules_package
                        else:
                            top = modules_package.split(".")[0]
                            self.root_aliases[top] = top
                    elif alias.name == "sys":
                        self.sys_aliases.add(alias.asname or "sys")
            elif isinstance(node, ast.ImportFrom) and node.module == "sys":
                self.sys_aliases.add("sys")

    def _is_sys_modules(self, node: ast.AST) -> bool:
        """``<sys alias>.modules``."""
        return (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id in self.sys_aliases
            and node.attr == "modules"
        )

    def visit_import_from(self, node: ast.ImportFrom) -> None:
        if node.level == 0 and node.module:
            if self.modules_package and node.module == self.modules_package:
                for alias in node.names:
                    if self.sibling(alias.name):
                        self.found.append(
                            f"Line {node.lineno}: from {node.module} "
                            f"import {alias.name}"
                        )
            elif self.target_of(node.module):
                self.found.append(f"Line {node.lineno}: from {node.module} import ...")
        elif node.level > 0:
            self._relative_import_from(node)

    def _relative_import_from(self, node: ast.ImportFrom) -> None:
        """Resolve against the file's package, then judge the absolute name: a
        relative import that stays inside the module is never cross-module
        (``from .catalog import X`` in ``billing/models`` is billing's own)."""
        dots = "." * node.level
        up = node.level - 1
        if up >= len(self.package):
            return  # beyond the top-level package: not importable
        base = self.package[: len(self.package) - up]
        if node.module:
            if self.target_of(".".join([*base, node.module])):
                self.found.append(
                    f"Line {node.lineno}: from {dots}{node.module} import ..."
                )
            return
        for alias in node.names:
            if self.target_of(".".join([*base, alias.name])):
                self.found.append(
                    f"Line {node.lineno}: from {dots} import {alias.name}"
                )

    def visit_import(self, node: ast.Import) -> None:
        for alias in node.names:
            if self.target_of(alias.name):
                self.found.append(f"Line {node.lineno}: import {alias.name}")

    def visit_call(self, node: ast.Call) -> None:
        func = node.func
        if (isinstance(func, ast.Name) and func.id == "getattr") or (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id == "builtins"
            and func.attr == "getattr"
        ):
            self._reflective_getattr(node, func)
            return
        first = _const_str(node.args[0]) if node.args else None
        if (
            isinstance(func, ast.Attribute)
            and self._is_sys_modules(func.value)
            and func.attr == "get"
            and first
            and self.target_of(first)
        ):
            self.found.append(f"Line {node.lineno}: sys.modules.get('{first}')")

    def _reflective_getattr(self, node: ast.Call, func: ast.expr) -> None:
        if not (
            len(node.args) >= 2
            and isinstance(node.args[0], ast.Name)
            and node.args[0].id in self.root_aliases
        ):
            return
        attr = _const_str(node.args[1])
        base = self.root_aliases[node.args[0].id]
        if attr and self.target_of(f"{base}.{attr}"):
            label = "getattr" if isinstance(func, ast.Name) else ("builtins.getattr")
            self.found.append(
                f"Line {node.lineno}: {label}({node.args[0].id}, '{attr}')"
            )

    def visit_subscript(self, node: ast.Subscript) -> None:
        if self._is_sys_modules(node.value):
            key = _const_str(node.slice)
            if key and self.target_of(key):
                self.found.append(f"Line {node.lineno}: sys.modules['{key}']")

    def visit_compare(self, node: ast.Compare) -> None:
        left = _const_str(node.left)
        if (
            left
            and node.comparators
            and self._is_sys_modules(node.comparators[0])
            and any(isinstance(op, ast.In | ast.NotIn) for op in node.ops)
            and self.target_of(left)
        ):
            self.found.append(
                f"Line {node.lineno}: membership check '{left}' in sys.modules"
            )

    def visit_attribute(self, node: ast.Attribute) -> None:
        root, attrs = _root_name_and_attrs(node)
        if root in self.root_aliases and attrs:
            # ``import sandloom`` + ``sandloom_identity`` / ``import sandloom as p`` +
            # ``p.identity`` / ``import helpdesk.modules`` + ``helpdesk.
            # modules.x`` — resolve the alias to the package it denotes.
            dotted = ".".join([self.root_aliases[root], *attrs])
            if self.target_of(dotted):
                self.found.append(
                    f"Line {node.lineno}: attribute access {root}."
                    f"{self.target_of(dotted)}"
                )


#: ``type(node)`` -> its :class:`_CrossModuleScan` visitor (AST node classes
#: are final, so an exact-type lookup equals the ``isinstance`` chain).
_CROSS_MODULE_VISITORS: dict[type[ast.AST], Callable[[_CrossModuleScan, Any], None]] = {
    ast.ImportFrom: _CrossModuleScan.visit_import_from,
    ast.Import: _CrossModuleScan.visit_import,
    ast.Call: _CrossModuleScan.visit_call,
    ast.Subscript: _CrossModuleScan.visit_subscript,
    ast.Compare: _CrossModuleScan.visit_compare,
    ast.Attribute: _CrossModuleScan.visit_attribute,
}


# --------------------------------------------------------------------------- #
# 2. Provider escape hatches (raw_client / raw_backend / raw)
# --------------------------------------------------------------------------- #

RAW_PROVIDER_METHODS = frozenset({"raw_client", "raw_backend", "raw", "redis_client"})


def find_raw_provider_calls(file_path: Path) -> list[str]:
    """Escape-hatch calls ``p.raw_client()`` — and the reflective spellings
    ``getattr(p, "raw_client")`` / ``operator.attrgetter("raw_client")``."""
    tree = parse_file(file_path)
    violations: list[str] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in RAW_PROVIDER_METHODS
        ):
            violations.append(f"Line {node.lineno}: .{node.func.attr}(...)")  # noqa: PERF401 - cold path (startup / diagnostics)
    for line, _target, attr in _reflective_attr_names(tree):
        if attr in RAW_PROVIDER_METHODS:
            violations.append(f"Line {line}: reflective access to '{attr}'")
    return violations


# --------------------------------------------------------------------------- #
# 3. Legacy infra globals / infra internals / raw backend SDKs
# --------------------------------------------------------------------------- #

#: Infra-internal framework modules a business module must never import.
FORBIDDEN_INFRA_MODULES = frozenset(
    {
        "sandloom.core._internal",
        "sandloom.core.eventing.event_bus",
        "sandloom.core.storage",
        "sandloom.core.drivers",
        "sandloom.core.sql_alchemy.models",
        # The RLS hook internals are kernel-only. The privileged system
        # channel (sandloom.core.drivers.system_db) is covered by the drivers
        # prefix above: a business module never reaches the system engine
        # (docs/advanced/security-model.md).
        "sandloom.core.sql_alchemy.tenant_rls",
        # For driver packages: a module asks for a capability and never
        # implements one. C002 misses it in the framework tree.
        "sandloom.driverkit",
    }
)
FORBIDDEN_FROM_CORE = frozenset({"get_db", "get_event_bus"})
FORBIDDEN_FROM_DI = frozenset({"get_cache", "declare_task"})
#: Concrete backend SDKs: reached only through a capability provider.
FORBIDDEN_BACKEND_ROOTS = frozenset(
    {"motor", "pymongo", "neo4j", "temporalio", "kafka", "boto3", "redis", "celery"}
)


def _is_forbidden_infra_module(module: str) -> bool:
    return any(
        module == m or module.startswith(m + ".") for m in FORBIDDEN_INFRA_MODULES
    )


def find_legacy_infra_imports(file_path: Path) -> list[str]:  # noqa: C901
    tree = parse_file(file_path)
    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = ", ".join(a.name for a in node.names)
            root = node.module.split(".")[0]
            if (
                root in FORBIDDEN_BACKEND_ROOTS
                or _is_forbidden_infra_module(node.module)
                # ``from sandloom import driverkit`` names the module as an alias.
                or any(
                    _is_forbidden_infra_module(f"{node.module}.{a.name}")
                    for a in node.names
                )
            ):
                violations.append(
                    f"Line {node.lineno}: from {node.module} import {names}"
                )
            elif node.module == "sandloom.core":
                for alias in node.names:
                    if alias.name in FORBIDDEN_FROM_CORE:
                        violations.append(  # noqa: PERF401 - cold path (startup / diagnostics)
                            f"Line {node.lineno}: from sandloom.core import "
                            f"{alias.name}"
                        )
            elif node.module == "sandloom.core.di":
                for alias in node.names:
                    if alias.name in FORBIDDEN_FROM_DI:
                        violations.append(  # noqa: PERF401 - cold path (startup / diagnostics)
                            f"Line {node.lineno}: from sandloom.core.di import "
                            f"{alias.name}"
                        )
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if (
                    _is_forbidden_infra_module(alias.name)
                    or alias.name.split(".")[0] in FORBIDDEN_BACKEND_ROOTS
                    # The bare package reaches every kernel module by attribute.
                    or alias.name == "sandloom"
                ):
                    violations.append(f"Line {node.lineno}: import {alias.name}")  # noqa: PERF401 - cold path (startup / diagnostics)
    # Dynamic imports of an infra-internal module (importlib / __import__,
    # under any alias) are the same bypass as a static import.
    for line, name, _text in dynamic_imports(tree):
        if (
            _is_forbidden_infra_module(name)
            or name.split(".")[0] in FORBIDDEN_BACKEND_ROOTS
            or name == "sandloom"
        ):
            violations.append(f"Line {line}: dynamic import of {name}")
    return violations


#: Database dialects: a module asks ``sandloom.sdk.data`` for what a dialect
#: offers (``CaseInsensitiveText``, ``partial_index``, ``conflict_insert``, ...).
DIALECT_MODULE = "sqlalchemy.dialects"
#: SQLAlchemy's built-in dialect names: ``<name>_<option>=`` keyword arguments
#: (``postgresql_where=``, ``sqlite_where=``) are that database's options.
DIALECT_NAMES = ("mariadb", "mssql", "mysql", "oracle", "postgresql", "sqlite")


def _is_dialect_module(module: str) -> bool:
    return module == DIALECT_MODULE or module.startswith(DIALECT_MODULE + ".")


#: The schema constructs whose ``<dialect>_<option>=`` keywords are dialect
#: options. Elsewhere such a keyword is an ordinary argument
#: (``sqlite_path=``, ``postgresql_dsn=``).
SCHEMA_CALLEES = frozenset(
    {
        "Index",
        "UniqueConstraint",
        "PrimaryKeyConstraint",
        "ForeignKeyConstraint",
        "CheckConstraint",
        "Table",
        "Column",
        "mapped_column",
        "ForeignKey",
        "create_index",
        "create_unique_constraint",
    }
)
_DIALECT_PREFIXES = tuple(f"{d}_" for d in DIALECT_NAMES)
#: Where SQLAlchemy keeps a schema construct's per-database options.
_DIALECT_OPTION_ATTRS = frozenset({"dialect_options", "dialect_kwargs"})


def _callee(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _keyword_names(node: ast.Call) -> list[str]:
    """Keyword names of a call, including the keys of a literal ``**{...}``."""
    names: list[str] = []
    for keyword in node.keywords:
        if keyword.arg is not None:
            names.append(keyword.arg)
        elif isinstance(keyword.value, ast.Dict):
            names.extend(
                key.value
                for key in keyword.value.keys
                if isinstance(key, ast.Constant) and isinstance(key.value, str)
            )
    return names


def _sqlalchemy_aliases(tree: ast.AST) -> set[str]:
    """Names bound to the ``sqlalchemy`` package (``import sqlalchemy as sa``)."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "sqlalchemy" or alias.name.startswith("sqlalchemy."):
                    names.add(alias.asname or "sqlalchemy")
    return names


def _dialect_option_key(node: ast.AST) -> str | None:
    """``x.dialect_options["postgresql"]``, ``x.dialect_kwargs["sqlite_where"]``
    or the same through ``.get(...)``: a read of one named database's option.
    A write of what a renderer returned names no database and passes."""
    if isinstance(node, ast.Subscript):
        holder, key = node.value, node.slice
    elif (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and node.args
    ):
        holder, key = node.func.value, node.args[0]
    else:
        return None
    if not (
        isinstance(holder, ast.Attribute)
        and holder.attr in _DIALECT_OPTION_ATTRS
        and isinstance(key, ast.Constant)
        and isinstance(key.value, str)
    ):
        return None
    name = key.value
    if name in DIALECT_NAMES or name.startswith(_DIALECT_PREFIXES):
        return f".{holder.attr}[{name!r}]"
    return None


def find_dialect_imports(file_path: Path) -> list[str]:
    """Code that only runs on one database: a ``sqlalchemy.dialects`` import
    (static, ``from sqlalchemy import dialects``, dynamic), the package reached
    by attribute (``sa.dialects.postgresql``), or a dialect's own option on a
    schema construct (``Index(..., postgresql_where=...)``) or read back from
    one (``index.dialect_options["postgresql"]``). SQL functions
    only one database has (``func.array_agg``) and raw SQL (a PostgreSQL cast
    ``::`` in ``text()``) are :func:`find_unportable_sql`'s (SANDLOOM-C031)."""
    tree = parse_file(file_path)
    aliases = _sqlalchemy_aliases(tree)
    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = ", ".join(a.name for a in node.names)
            if _is_dialect_module(node.module) or (
                node.module == "sqlalchemy"
                and any(a.name == "dialects" for a in node.names)
            ):
                violations.append(
                    f"Line {node.lineno}: from {node.module} import {names}"
                )
        elif isinstance(node, ast.Import):
            violations.extend(
                f"Line {node.lineno}: import {alias.name}"
                for alias in node.names
                if _is_dialect_module(alias.name)
            )
        elif (
            isinstance(node, ast.Attribute)
            and node.attr == "dialects"
            and isinstance(node.value, ast.Name)
            and node.value.id in aliases
        ):
            violations.append(f"Line {node.lineno}: {node.value.id}.dialects")
        elif (key := _dialect_option_key(node)) is not None:
            # ``index.dialect_options["postgresql"]["where"]``: one database's
            # option of a schema construct, read back.
            violations.append(
                f"Line {getattr(node, 'lineno', 0)}: {key} reads one database's option "
                "(keep the value in your own constant)"
            )
        elif isinstance(node, ast.Call) and _callee(node) in SCHEMA_CALLEES:
            violations.extend(
                f"Line {node.lineno}: dialect option {name}= "
                "(use partial_index / search_index)"
                for name in _keyword_names(node)
                if name.startswith(_DIALECT_PREFIXES)
            )
    for line, name, _text in dynamic_imports(tree):
        if _is_dialect_module(name):
            violations.append(f"Line {line}: dynamic import of {name}")
    return violations


def _is_true(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value is True


def _aware_datetime_type(node: ast.Call) -> bool:
    """``DateTime`` / ``TIMESTAMP`` called with ``timezone=True`` or a
    positional ``True`` (their first parameter)."""
    if _callee(node) not in ("DateTime", "TIMESTAMP"):
        return False
    if node.args and _is_true(node.args[0]):
        return True
    return any(k.arg == "timezone" and _is_true(k.value) for k in node.keywords)


def find_bare_aware_datetimes(file_path: Path) -> list[str]:
    """A column type ``DateTime(timezone=True)`` (``sa.DateTime(True)``,
    ``TIMESTAMP(timezone=True)`` too): SQLite keeps no offset, so it reads
    back naive there and compares with nothing a module writes;
    ``UtcDateTime()`` (a beginner name of ``sandloom.sdk``) is the same
    ``timestamptz`` on PostgreSQL and reads back in UTC everywhere
    (SANDLOOM-C029)."""
    tree = parse_file(file_path)
    return [
        f"Line {node.lineno}: {_callee(node)}(timezone=True); use UtcDateTime() "
        "from sandloom.sdk (the same timestamptz, UTC on every database)"
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and _aware_datetime_type(node)
    ]


# --------------------------------------------------------------------------- #
# 3a. Portable SQL: SQL functions and raw SQL every database runs
# --------------------------------------------------------------------------- #

#: Comment that admits ONE raw SQL construct; it must carry a reason.
RAW_SQL_MARKER = "# sandloom: raw-sql"

#: The ``sqlalchemy`` names that write raw SQL: their text goes to the
#: database unread, so no renderer can make it portable.
RAW_SQL_CALLABLES = frozenset({"text", "literal_column", "DDL"})

#: Statement methods that splice text into the SQL a statement renders:
#: ``.prefix_with("OR IGNORE")``, ``.suffix_with(...)``, ``.with_hint(...)``
#: (the classic one-database upsert and hint spellings).
RAW_SQL_CLAUSES = frozenset({"prefix_with", "suffix_with", "with_hint"})

#: A raw SQL text every database reads alike: a number, a quoted string,
#: ``NULL``, ``TRUE`` or ``FALSE`` (``server_default=text("0")``).
_PORTABLE_LITERAL = re.compile(
    r"\s*(?:-?\d+(?:\.\d+)?|'(?:[^']|'')*'|NULL|TRUE|FALSE)\s*", re.IGNORECASE
)

#: The test marker that ties a test to a database feature
#: (``sandloom.sdk.testing.skip_unless_db_feature``); a test carrying it runs
#: only where the feature is, so its SQL may use it.
_DB_FEATURE_MARKERS = frozenset({"skip_unless_db_feature", "sandloom_db_feature"})


def _sqlalchemy_bindings(tree: ast.AST) -> tuple[dict[str, str], list[int]]:
    """Local name -> the ``sqlalchemy`` path it is bound to
    (``import sqlalchemy as sa`` -> ``sqlalchemy``, ``from sqlalchemy import
    func as f`` -> ``sqlalchemy.func``), and the lines of a star import from
    ``sqlalchemy.sql.functions``, which hides the functions a file uses. A
    star import from ``sqlalchemy`` binds ``func`` and the raw SQL names."""
    bound: dict[str, str] = {}
    hidden: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "sqlalchemy":
                    bound[alias.asname or "sqlalchemy"] = (
                        alias.name if alias.asname else "sqlalchemy"
                    )
        elif (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and (node.module or "").split(".")[0] == "sqlalchemy"
        ):
            hidden.extend(_bind_from_import(node, bound))
    return bound, hidden


def _bind_from_import(node: ast.ImportFrom, bound: dict[str, str]) -> list[int]:
    """Bind the names of one ``from sqlalchemy... import``; the line when it
    is a star import of ``sqlalchemy.sql.functions``."""
    module = node.module or ""
    hidden: list[int] = []
    for alias in node.names:
        if alias.name != "*":
            bound[alias.asname or alias.name] = f"{module}.{alias.name}"
        elif module == "sqlalchemy.sql.functions":
            hidden.append(node.lineno)
        else:
            for name in ("func", *RAW_SQL_CALLABLES):
                bound.setdefault(name, f"{module}.{name}")
    return hidden


def _sqlalchemy_path(expr: ast.AST, bound: dict[str, str]) -> str | None:
    """The dotted ``sqlalchemy`` path ``expr`` names, or ``None``."""
    root, attrs = _root_name_and_attrs(expr)
    if root is None or root not in bound:
        return None
    return ".".join([bound[root], *attrs])


def _sql_function_name(path: str) -> str | None:
    """The SQL function a ``sqlalchemy`` path calls: ``<...>.func.<name>``, or
    a generic function class of ``sqlalchemy.sql.functions`` by its name."""
    parts = path.split(".")
    if "func" in parts:
        index = parts.index("func")
        return parts[index + 1] if index + 1 < len(parts) else None
    if len(parts) == 4 and parts[:3] == ["sqlalchemy", "sql", "functions"]:
        name = parts[3]
        return name.lower() if name[:1].islower() else None
    return None


def _raw_sql_text(node: ast.Call) -> str | None:
    """The literal text of a raw SQL call's first argument (an f-string's
    literal parts), or ``None`` when it is computed."""
    if not node.args:
        return None
    first = node.args[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return first.value
    if isinstance(first, ast.JoinedStr):
        return "".join(
            v.value
            for v in first.values
            if isinstance(v, ast.Constant) and isinstance(v.value, str)
        )
    return None


def _carries_db_feature_marker(node: ast.AST) -> bool:
    """A test function or class decorated with ``skip_unless_db_feature(...)``
    (or ``pytest.mark.sandloom_db_feature``)."""
    decorators = getattr(node, "decorator_list", [])
    return any(
        _callee(dec) in _DB_FEATURE_MARKERS
        for dec in decorators
        if isinstance(dec, ast.Call)
    )


def _file_db_feature_marker(tree: ast.AST) -> bool:
    """A module-level ``pytestmark`` that carries ``skip_unless_db_feature``."""
    for stmt in getattr(tree, "body", []):
        targets = (
            stmt.targets
            if isinstance(stmt, ast.Assign)
            else [stmt.target]
            if isinstance(stmt, ast.AnnAssign)
            else []
        )
        if not any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in targets):
            continue
        value = getattr(stmt, "value", None)
        if value is not None and any(
            isinstance(n, ast.Call) and _callee(n) in _DB_FEATURE_MARKERS
            for n in ast.walk(value)
        ):
            return True
    return False


def _all_lines(tree: ast.AST) -> set[int]:
    """Every line a node of ``tree`` starts on."""
    return {n.lineno for n in ast.walk(tree) if hasattr(n, "lineno")}


def _feature_scoped_lines(tree: ast.AST) -> set[int]:
    """The lines of every test function or class that carries a database
    feature marker: its SQL runs only where the feature is."""
    lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ) and _carries_db_feature_marker(node):
            lines.update(range(node.lineno, (node.end_lineno or node.lineno) + 1))
    return lines


def find_unportable_sql(
    file_path: Path, *, portable_functions: Iterable[str], test_file: bool = False
) -> list[str]:
    """SQL a static check can see is not every database's (SANDLOOM-C031).

    - ``func.<name>`` (``sa.func``, an alias of ``func``, a generic function
      of ``sqlalchemy.sql.functions``) whose name is not in
      ``portable_functions``: a name only one database knows, or one that
      answers differently (``now()``: a transaction's start on PostgreSQL,
      whole seconds outside the stored time format on SQLite);
    - raw SQL: ``text()``, ``literal_column()``, ``DDL()``,
      ``exec_driver_sql()``, ``.op()`` / ``.bool_op()``, unless a line of the
      call, or the line above it, carries ``# sandloom: raw-sql <reason>``. A
      text that is only a number, a quoted string, ``NULL``, ``TRUE`` or
      ``FALSE`` is every database's. A PostgreSQL cast (``::``) in raw SQL is
      a finding the marker does not admit;
    - a star import from ``sqlalchemy.sql.functions``, which hides the names;
    - code that asks which database runs it (``x.dialect.name``,
      ``dialect_name()``, ``get_backend_name()``) or a database URL literal
      naming a backend (``"postgresql+asyncpg://..."``), admitted only by the
      raw-sql marker, in feature-gated tests too.

    In a test file (``test_file=True``), a test or class decorated with
    ``skip_unless_db_feature(...)``, or a file whose ``pytestmark`` carries
    it, runs only where its feature is: its SQL is not reported.
    """
    source, tree = _parsed(file_path)
    scan = _PortableSqlScan(tree, source.splitlines(), frozenset(portable_functions))
    scoped: set[int] = set()
    if test_file:
        scoped = (
            _all_lines(tree)
            if _file_db_feature_marker(tree)
            else _feature_scoped_lines(tree)
        )
    for node in ast.walk(tree):
        scan.dialect_read(node)
        if getattr(node, "lineno", None) not in scoped:
            scan.visit(node)
    return sorted(scan.out, key=lambda d: int(d.split(":", 1)[0].removeprefix("Line ")))


#: A string that starts as a database URL naming a backend (and a DBAPI):
#: ``postgresql://``, ``postgresql+asyncpg://``, ``sqlite+aiosqlite://``.
_DATABASE_URL_LITERAL = re.compile(
    r"(?:postgres(?:ql)?|sqlite|mysql|mariadb|mssql|oracle)(?:\+\w+)?://",
    re.IGNORECASE,
)


class _PortableSqlScan:
    """The findings of :func:`find_unportable_sql`, one node at a time."""

    def __init__(self, tree: ast.AST, lines: list[str], portable: frozenset[str]):
        self.lines = lines
        self.portable = portable
        self.bound, hidden = _sqlalchemy_bindings(tree)
        self.reported: set[int] = set()
        self.out = [
            f"Line {line}: from sqlalchemy.sql.functions import * hides the SQL "
            "functions this file calls; import func"
            for line in hidden
        ]

    def visit(self, node: ast.AST) -> None:
        if id(node) in self.reported:
            return
        if isinstance(node, ast.Attribute):
            path = _sqlalchemy_path(node, self.bound)
            self._function(node, _sql_function_name(path) if path else None)
        elif isinstance(node, ast.Name) and node.id in self.bound:
            # ``from sqlalchemy.sql.functions import now`` then ``now()``.
            self._function(node, _sql_function_name(self.bound[node.id]))
        elif isinstance(node, ast.Call):
            self._raw(node)

    def _function(self, node: ast.Attribute | ast.Name, name: str | None) -> None:
        if name is None or name in self.portable:
            return
        # Report the outermost attribute only (``func.a.b`` once).
        self.reported.update(id(n) for n in ast.walk(node))
        self.out.append(
            f"Line {node.lineno}: func.{name}() is not portable; "
            f"{sql_function_hint(name)}"
        )

    def _marked(self, node: ast.expr) -> bool:
        """The marker on a line of ``node``, or alone on the line above it (a
        trailing marker on the previous statement is that statement's)."""
        last = node.end_lineno or node.lineno
        on_node = any(
            _has_marker(self.lines[i - 1], RAW_SQL_MARKER)
            for i in range(node.lineno, last + 1)
        )
        above = self.lines[node.lineno - 2] if node.lineno > 1 else ""
        return on_node or (
            above.lstrip().startswith("#") and _has_marker(above, RAW_SQL_MARKER)
        )

    def dialect_read(self, node: ast.AST) -> None:
        """``x.dialect.name``, ``dialect_name(x)``, ``url.get_backend_name()``,
        or a database URL literal naming a backend (``"postgresql://..."``,
        ``"sqlite+aiosqlite://..."``, ``create_mock_engine("postgresql://")``):
        code that asks which database it runs on, or picks one. Only the
        raw-sql marker admits it; a database feature marker does not."""
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and (url := _DATABASE_URL_LITERAL.match(node.value))
        ):
            if not self._marked(node):
                self.out.append(
                    f"Line {node.lineno}: the database URL {url.group(0)!r} "
                    "names a backend; take the database from the "
                    "configuration (settings.database_url, the test's engine "
                    "or session) or compile against the bind's dialect, or "
                    f"mark a reviewed line `{RAW_SQL_MARKER} <reason>`"
                )
        elif (
            isinstance(node, ast.Attribute)
            and node.attr == "name"
            and isinstance(node.value, ast.Attribute)
            and node.value.attr == "dialect"
        ):
            self._dialect_hit(node, ".dialect.name")
        elif isinstance(node, ast.Call) and _callee(node) in (
            "dialect_name",
            "get_backend_name",
        ):
            self._dialect_hit(node, f"{_callee(node)}()")

    def _dialect_hit(self, node: ast.expr, asked: str) -> None:
        if self._marked(node):
            return
        self.out.append(
            f"Line {node.lineno}: {asked} asks which database runs the code; "
            "ask for what it needs instead: a database feature "
            "(CapabilityRequirement), or in a test "
            "skip_unless_db_feature(...) (a race test: "
            'skip_unless_db_feature("concurrent_writers")) or '
            "has_optimized_reads() from sandloom.sdk.testing"
        )

    def _raw(self, node: ast.Call) -> None:
        raw = _raw_sql_call(node, self.bound)
        if raw is None:
            return
        text = _raw_sql_text(node)
        literal = text is not None and _PORTABLE_LITERAL.fullmatch(text)
        if literal and not raw.startswith("."):
            return
        if text is not None and "::" in text:
            self.out.append(
                f"Line {node.lineno}: a PostgreSQL cast (::) in {raw}; "
                "use sa.cast(expr, Type)"
            )
        elif not self._marked(node):
            self.out.append(
                f"Line {node.lineno}: raw SQL in {raw} reaches the database "
                "unread; write it with SQLAlchemy expressions and the "
                "sandloom.sdk.data forms, or mark a reviewed line "
                f"`{RAW_SQL_MARKER} <reason>`"
            )


def _raw_sql_call(node: ast.Call, bound: dict[str, str]) -> str | None:
    """How ``node`` writes raw SQL (``text()``, ``.op()``, ...), or ``None``."""
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr in ("op", "bool_op"):
        return f".{func.attr}()" if node.args else None
    if isinstance(func, ast.Attribute) and func.attr in RAW_SQL_CLAUSES:
        # ``.prefix_with("OR IGNORE")``: text one database's grammar reads.
        literal = any(
            isinstance(a, ast.JoinedStr)
            or (isinstance(a, ast.Constant) and isinstance(a.value, str))
            for a in node.args
        )
        return f".{func.attr}()" if literal else None
    if isinstance(func, ast.Attribute) and func.attr == "exec_driver_sql":
        return "exec_driver_sql()"
    path = _sqlalchemy_path(func, bound)
    if path is None:
        return None
    last = path.rsplit(".", 1)[-1]
    return f"{last}()" if last in RAW_SQL_CALLABLES else None


#: The ``sandloom.sdk.data`` form, or the portable SQL, that replaces a SQL
#: function only one database has (or that answers differently on each):
#: ``(names, name prefixes, fix)``.
_SQL_FUNCTION_HINTS: tuple[tuple[frozenset[str], tuple[str, ...], str], ...] = (
    (
        frozenset(
            {
                "now",
                "current_timestamp",
                "clock_timestamp",
                "localtimestamp",
                "statement_timestamp",
                "transaction_timestamp",
                "current_time",
                "localtime",
                "sysdate",
            }
        ),
        (),
        "use WallClock() from sandloom.sdk.data (the database's clock at the "
        "statement, read back in UTC on every database) or bind "
        "datetime.now(UTC)",
    ),
    (
        frozenset({"array_agg", "json_group_array", "string_agg", "group_concat"}),
        (),
        "use aggregate_list() from sandloom.sdk.data",
    ),
    (
        frozenset({"to_tsvector", "to_tsquery", "plainto_tsquery", "ts_rank"}),
        ("websearch_to_tsquery",),
        "use fulltext_index() and matches() from sandloom.sdk.data",
    ),
    (
        frozenset(),
        ("json_", "jsonb_"),
        "use json_path() / json_contains() from sandloom.sdk.data",
    ),
    (
        frozenset(),
        ("pg_advisory_",),
        "use transaction_lock() from sandloom.sdk.data",
    ),
    (
        frozenset({"gen_random_uuid"}),
        ("uuid_generate_",),
        "use default=new_id from sandloom.sdk.data",
    ),
    (
        frozenset({"greatest", "least"}),
        (),
        "use a CASE expression (sqlalchemy.case; for non-NULL operands)",
    ),
    (
        frozenset({"lower", "upper"}),
        (),
        "SQLite folds ASCII only: compare a CaseInsensitiveText column from "
        "sandloom.sdk.data (case-insensitive for ASCII on SQLite too), or fold "
        "in Python",
    ),
    (
        frozenset({"avg"}),
        (),
        "PostgreSQL answers a Decimal, SQLite a float: cast it explicitly, "
        "sa.cast(func.avg(x), Float), and waive that line with "
        "`# sandloom: allow portable-sql <reason>`",
    ),
)


def sql_function_hint(name: str) -> str:
    """The fix for a SQL function outside the portable list."""
    for names, prefixes, hint in _SQL_FUNCTION_HINTS:
        if name in names or name.startswith(prefixes):
            return hint
    return (
        "use a portable form from sandloom.sdk.data, or declare a database "
        "feature form (the portable SQL functions: "
        "docs/modules/database/conventions.md)"
    )


# --------------------------------------------------------------------------- #
# 3b. Kernel handles: no core.event_bus / .infra / .service_registry / state.core
# --------------------------------------------------------------------------- #

#: Attribute names that are kernel handles a business module must not touch.
#: At runtime a module gets the read-only ``CoreRuntime`` view (``get_core``)
#: and at registration the ``ModuleAPI``; neither exposes these, so reaching
#: them by attribute on whatever object a module holds is a bypass.
#: ``_facade`` is the full facade behind the view, and ``claims_contributors``
#: every module's registered contributor (another module's is an issuer it
#: would mint as: ADR-0014 decision 5).
KERNEL_HANDLE_ATTRIBUTES = frozenset(
    {
        "_facade",
        "claims_contributors",
        "event_bus",
        "infra",
        "service_registry",
        "set_event_bus",
        "set_infra",
        "set_service_resolver",
    }
)


def find_kernel_handle_access_in_source(source: str) -> list[str]:
    """Forbidden kernel-handle accesses in ``source`` (see :func:`find_...`)."""
    return _kernel_handle_hits(ast.parse(source))


def _kernel_handle_hits(tree: ast.AST) -> list[str]:
    violations: list[str] = []
    for line, target, attr in _reflective_attr_names(tree):
        # getattr(core, "event_bus") / attrgetter("infra") / getattr(state,
        # "core") — the reflective spellings of the attribute accesses below.
        if attr in KERNEL_HANDLE_ATTRIBUTES:
            violations.append(f"Line {line}: reflective access to '{attr}'")
        elif attr == "core" and (
            (isinstance(target, ast.Attribute) and target.attr == "state")
            or (isinstance(target, ast.Name) and target.id == "state")
        ):
            violations.append(f"Line {line}: reflective access to state.core")
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        if node.attr in KERNEL_HANDLE_ATTRIBUTES:
            violations.append(f"Line {node.lineno}: .{node.attr}")
        # request.app.state.core — the FULL facade behind get_core's view.
        if (
            node.attr == "core"
            and isinstance(node.value, ast.Attribute)
            and node.value.attr == "state"
        ):
            violations.append(f"Line {node.lineno}: .state.core")
    return violations


def find_kernel_handle_access(file_path: Path) -> list[str]:
    """Kernel handles reached by attribute in a business-module file.

    Publish with ``publish_event`` (outbox), react with
    ``register_event_consumer``, resolve infrastructure with
    ``core.cache()/database()/capability()`` or the ``Capability`` dependency
    and contracts with ``core.get_service`` — never ``core.event_bus`` /
    ``core.infra`` / ``core.service_registry`` / ``app.state.core``. (Provider
    escape hatches such as ``.raw_client()`` are the ``raw-provider`` rule.)
    """
    return _kernel_handle_hits(parse_file(file_path))


# --------------------------------------------------------------------------- #
# 4. UoW boundary: business code never commits / rolls back
# --------------------------------------------------------------------------- #

UOW_FORBIDDEN_METHODS = frozenset({"commit", "rollback"})


def find_uow_boundary_breaks(file_path: Path) -> list[str]:
    violations: list[str] = []
    for node in ast.walk(parse_file(file_path)):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in UOW_FORBIDDEN_METHODS
            and not node.args
            and not node.keywords
        ):
            violations.append(f"Line {node.lineno}: .{node.func.attr}()")  # noqa: PERF401 - cold path (startup / diagnostics)
    return violations


def find_unawaited_get_core(file_path: Path) -> list[str]:
    """Direct ``get_core(request)`` calls that are not awaited (0.6.0 break).

    ``sandloom.core.di.get_core`` is ``async`` since 0.6.0 (no thread-pool hop per
    request). ``Depends(get_core)`` is unchanged; a DIRECT call must be
    ``await get_core(request)`` — or use the sync accessor
    ``core_from_request(request)``. An un-awaited call returns a coroutine
    (and a "never awaited" warning) instead of the runtime.
    """
    tree = parse_file(file_path)
    awaited = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Await)}
    out: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or id(node) in awaited:
            continue
        func = node.func
        name = (
            func.id
            if isinstance(func, ast.Name)
            else func.attr
            if isinstance(func, ast.Attribute)
            else None
        )
        if name == "get_core" and (node.args or node.keywords):
            out.append(
                f"Line {node.lineno}: get_core(...) not awaited — use "
                "`await get_core(request)` or `core_from_request(request)`"
            )
    return out


#: Write-path effects whose ``required=False`` form is best-effort (0.7).
BEST_EFFORT_EFFECTS = frozenset(
    {"publish_event", "publish_event_versions", "record_audit"}
)

#: Comment that allows ONE best-effort call; it must carry a justification.
BEST_EFFORT_MARKER = "# sandloom: best-effort"


def _best_effort_effect_names(tree: ast.AST) -> dict[str, str]:
    """Local name -> effect it is bound to (``publish_event as emit``, ``emit =
    publish_event``, ``emit = di.publish_event``); the plain names map to
    themselves."""
    names = {n: n for n in BEST_EFFORT_EFFECTS}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in BEST_EFFORT_EFFECTS and alias.asname:
                    names[alias.asname] = alias.name
    # One level of plain re-binding (``functools.partial`` is not followed).
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            value = node.value
            if isinstance(value, ast.Name) and value.id in names:
                names[node.targets[0].id] = names[value.id]
            elif isinstance(value, ast.Attribute) and value.attr in BEST_EFFORT_EFFECTS:
                names[node.targets[0].id] = value.attr
    return names


def find_unmarked_best_effort_effects(file_path: Path) -> list[str]:  # noqa: C901
    """``publish_event`` / ``record_audit`` downgraded to best-effort, unmarked.

    Since 0.7 both are GUARANTEED by default (outside a Unit of Work they
    raise). ``required=False`` — or any non-literal ``required=`` the analyzer
    cannot prove is ``True``, including one that may arrive through
    ``**kwargs`` — opts into best-effort: an event published straight to the
    bus (no outbox, no retry) or an audit record silently skipped. A business
    module may do that only with an explicit ``# sandloom: best-effort <reason>``
    comment on a line of the call or on the line directly above it. Aliased
    imports (``publish_event as emit``) and re-bound names count as the effect.
    """
    source, tree = _parsed(file_path)
    lines = source.splitlines()
    effects = _best_effort_effect_names(tree)
    out: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name):
            name = effects.get(func.id)
        elif isinstance(func, ast.Attribute) and func.attr in BEST_EFFORT_EFFECTS:
            name = func.attr
        else:
            name = None
        if name is None:
            continue
        kw = next((k for k in node.keywords if k.arg == "required"), None)
        splat = next((k for k in node.keywords if k.arg is None), None)
        if kw is None and splat is None:
            continue
        if kw is not None and (
            isinstance(kw.value, ast.Constant) and kw.value.value is True
        ):
            continue
        first = max(node.lineno - 1, 1)
        last = node.end_lineno or node.lineno
        if any(_has_best_effort_marker(lines[i - 1]) for i in range(first, last + 1)):
            continue
        shown = func.id if isinstance(func, ast.Name) else name
        if shown != name:
            shown = f"{shown} (= {name})"
        if kw is not None:
            required = f"required={ast.unparse(kw.value)}"
        else:
            assert splat is not None  # noqa: S101 - type narrowing of an invariant
            required = f"**{ast.unparse(splat.value)}"
        out.append(
            f"Line {node.lineno}: {shown}(..., {required}) "
            f"is best-effort — drop it (guaranteed, needs a UoW) or justify it "
            f"with `{BEST_EFFORT_MARKER} <reason>`"
        )
    return out


def _has_best_effort_marker(line: str) -> bool:
    return _has_marker(line, BEST_EFFORT_MARKER)


def _has_marker(line: str, marker: str) -> bool:
    """``marker`` on ``line`` followed by a non-empty justification."""
    idx = line.find(marker)
    return idx >= 0 and bool(line[idx + len(marker) :].strip(" :-—"))


# --------------------------------------------------------------------------- #
# 5. Endpoints only in the API layer
# --------------------------------------------------------------------------- #


def find_endpoints_outside_api(
    file_path: Path, *, module_root: Path | None = None
) -> list[str]:
    """Endpoints defined in a non-API file (empty for API-layer files).

    ``module_root`` is the business module's directory; the API layer is
    judged on the path relative to it (see :func:`is_api_file`).
    """
    if is_api_file(file_path, module_root):
        return []
    try:
        tree = parse_file(file_path)
    except SyntaxError:
        return []
    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            decs = [d for d in node.decorator_list if is_endpoint_decorator(d)]
            if decs:
                methods = sorted({m for m in map(endpoint_method, decs) if m})
                violations.append(
                    f"Line {node.lineno}: endpoint ({', '.join(methods) or 'router'})"
                    f" defined in non-API file: function '{node.name}'"
                )
    return violations


# --------------------------------------------------------------------------- #
# 6. No ORM / SQLAlchemy leakage into endpoint files
# --------------------------------------------------------------------------- #


def _is_models_module(name: str, roots: Sequence[str]) -> bool:
    return any(name.startswith(r + ".") for r in roots) and ".models" in name


def collect_models_imports(  # noqa: C901
    tree: ast.AST, *, model_roots: Sequence[str] = ("sandloom",)
) -> tuple[set[str], set[str], list[tuple[int, str]], list[tuple[int, str]]]:
    """``(models_aliases, imported_model_names, model_imports, sqlalchemy_imports)``.

    ``model_roots`` are the top-level packages whose ``.models`` count as ORM
    (``sandloom`` for the framework; an application adds its own package).
    """
    models_aliases: set[str] = set()
    imported_model_names: set[str] = set()
    import_violations: list[tuple[int, str]] = []
    sqlalchemy_violations: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                fullname = alias.name
                if fullname.startswith("sqlalchemy"):
                    sqlalchemy_violations.append((node.lineno, f"import {fullname}"))
                if _is_models_module(fullname, model_roots):
                    import_violations.append((node.lineno, f"import {fullname}"))
                    if alias.asname:
                        models_aliases.add(alias.asname)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod.startswith("sqlalchemy"):
                target = ", ".join(a.asname or a.name for a in node.names)
                sqlalchemy_violations.append(
                    (node.lineno, f"from {mod} import {target}")
                )
            if _is_models_module(mod, model_roots):
                targets = ", ".join(a.asname or a.name for a in node.names)
                import_violations.append((node.lineno, f"from {mod} import {targets}"))
                for a in node.names:
                    imported_model_names.add(a.asname or a.name)
            if any(mod.startswith(r + ".") for r in model_roots) and (
                ".models" not in mod
            ):
                for a in node.names:
                    if a.name == "models":
                        models_aliases.add(a.asname or "models")
                        import_violations.append(
                            (node.lineno, f"from {mod} import {a.asname or a.name}")
                        )
            # Relative ``from ..models import X`` / ``from .. import models``.
            if node.level > 0:
                if (
                    mod == "models"
                    or mod.startswith("models.")
                    or (".models" in f".{mod}")
                ):
                    targets = ", ".join(a.asname or a.name for a in node.names)
                    import_violations.append(
                        (node.lineno, f"from {'.' * node.level}{mod} import {targets}")
                    )
                    for a in node.names:
                        imported_model_names.add(a.asname or a.name)
                elif not mod:
                    for a in node.names:
                        if a.name == "models":
                            models_aliases.add(a.asname or "models")
                            import_violations.append(
                                (node.lineno, f"from {'.' * node.level} import models")
                            )
    return (
        models_aliases,
        imported_model_names,
        import_violations,
        sqlalchemy_violations,
    )


def _annotation_uses_orm(  # noqa: C901
    expr: ast.AST, models_aliases: set[str], imported_model_names: set[str]
) -> tuple[bool, str]:
    if isinstance(expr, ast.Name):
        if expr.id in imported_model_names:
            return True, f"annotation references ORM model '{expr.id}'"
        return False, ""
    if isinstance(expr, ast.Attribute):
        root, attrs = _root_name_and_attrs(expr)
        if root in models_aliases:
            dotted = ".".join([root, *attrs])
            return True, f"annotation references ORM model via alias '{dotted}'"
        if root in imported_model_names:
            return True, f"annotation references ORM model '{root}'"
        return False, ""
    if isinstance(expr, ast.Subscript):
        ok, msg = _annotation_uses_orm(expr.value, models_aliases, imported_model_names)
        if ok:
            return ok, msg
        elts = expr.slice.elts if isinstance(expr.slice, ast.Tuple) else [expr.slice]
        for elt in elts:
            ok, msg = _annotation_uses_orm(elt, models_aliases, imported_model_names)
            if ok:
                return ok, msg
        return False, ""
    if isinstance(expr, ast.BinOp):  # ``Model | None``
        for side in (expr.left, expr.right):
            ok, msg = _annotation_uses_orm(side, models_aliases, imported_model_names)
            if ok:
                return ok, msg
        return False, ""
    if isinstance(expr, ast.Tuple | ast.List | ast.Set):
        for elt in expr.elts:
            ok, msg = _annotation_uses_orm(elt, models_aliases, imported_model_names)
            if ok:
                return ok, msg
    return False, ""


def scan_endpoint(  # noqa: C901
    func: ast.FunctionDef | ast.AsyncFunctionDef,
    models_aliases: set[str],
    imported_model_names: set[str],
) -> list[str]:
    violations: list[str] = []
    for dec in func.decorator_list:
        if isinstance(dec, ast.Call) and is_endpoint_decorator(dec):
            for kw in dec.keywords or []:
                if kw.arg == "response_model":
                    ok, msg = _annotation_uses_orm(
                        kw.value, models_aliases, imported_model_names
                    )
                    if ok:
                        violations.append(f"Line {dec.lineno}: response_model {msg}")
    if func.returns:
        ok, msg = _annotation_uses_orm(
            func.returns, models_aliases, imported_model_names
        )
        if ok:
            violations.append(f"Line {func.lineno}: function return {msg}")
    args = [
        *getattr(func.args, "posonlyargs", []),
        *func.args.args,
        *func.args.kwonlyargs,
    ]
    if func.args.vararg:
        args.append(func.args.vararg)
    if func.args.kwarg:
        args.append(func.args.kwarg)
    for arg in args:
        if arg.annotation:
            ok, msg = _annotation_uses_orm(
                arg.annotation, models_aliases, imported_model_names
            )
            if ok:
                violations.append(f"Line {arg.lineno}: parameter {msg}")
    for node in ast.walk(func):
        if isinstance(node, ast.Name) and node.id in imported_model_names:
            violations.append(f"Line {node.lineno}: body uses ORM model '{node.id}'")
        elif isinstance(node, ast.Attribute):
            root, attrs = _root_name_and_attrs(node)
            if root in models_aliases and attrs:
                violations.append(
                    f"Line {node.lineno}: body uses ORM via alias '{root}.{attrs[0]}'"
                )
    return violations


def find_orm_leakage(
    file_path: Path, *, model_roots: Sequence[str] = ("sandloom",)
) -> list[str]:
    """ORM/SQLAlchemy leakage in a file that defines endpoints."""
    try:
        tree = parse_file(file_path)
    except SyntaxError:
        return []
    if not has_any_endpoint(tree):
        return []
    aliases, names, model_imports, sqla_imports = collect_models_imports(
        tree, model_roots=model_roots
    )
    violations = [
        f"Line {ln}: import of ORM models in endpoint file: {text}"
        for ln, text in model_imports
    ] + [
        f"Line {ln}: sqlalchemy import in endpoint file: {text}"
        for ln, text in sqla_imports
    ]
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and any(
            is_endpoint_decorator(d) for d in node.decorator_list
        ):
            violations += scan_endpoint(node, aliases, names)
    return violations


# --------------------------------------------------------------------------- #
# 7. Schemas (DTOs) never import ORM / SQLAlchemy
# --------------------------------------------------------------------------- #


def _names_models(dotted: str) -> bool:
    return "models" in dotted.split(".")


def find_schema_orm_imports(file_path: Path) -> list[str]:
    """ORM / SQLAlchemy imports in a module's ``schemas`` (package or file).

    Every spelling of a ``models`` import counts: ``import x.models``,
    ``from x.models import M``, ``from x import models``, the relative
    ``from ..models import M`` / ``from .. import models``, and a dynamic
    import of a ``*.models`` module; so does any ``sqlalchemy`` import.
    """
    tree = parse_file(file_path)
    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _names_models(alias.name) or alias.name.startswith("sqlalchemy"):
                    violations.append(f"Line {node.lineno}: import {alias.name}")  # noqa: PERF401 - cold path (startup / diagnostics)
        elif isinstance(node, ast.ImportFrom):
            names = ", ".join(a.name for a in node.names)
            mod = node.module or ""
            shown = f"{'.' * node.level}{mod}"
            if (
                _names_models(mod)
                or (node.level == 0 and mod.startswith("sqlalchemy"))
                or any(a.name == "models" for a in node.names)
            ):
                violations.append(f"Line {node.lineno}: from {shown} import {names}")
    for line, name, text in dynamic_imports(tree):
        if _names_models(name) or name.startswith("sqlalchemy"):
            violations.append(f"Line {line}: {text}")
    return violations


# --------------------------------------------------------------------------- #
# 8. Module tests reach the framework only through sandloom.core.testing
# --------------------------------------------------------------------------- #

#: Kernel internals a module's TESTS must not import: the harness
#: (``sandloom.core.testing`` — plugin fixtures, ``make_user_headers``, UoW helpers)
#: covers what they were used for, and it is the one surface the framework
#: keeps stable for tests.
FORBIDDEN_TEST_IMPORTS = frozenset(
    {
        "sandloom.core._internal",
        "sandloom.core.sql_alchemy",
        "sandloom.core.database",
        "sandloom.core.drivers",
    }
)


def _is_forbidden_test_import(module: str) -> bool:
    return any(
        module == m or module.startswith(m + ".") for m in FORBIDDEN_TEST_IMPORTS
    )


def kernel_internal_test_imports(file_path: Path) -> list[tuple[int, str, str]]:
    """``(line, imported module, source text)`` of each kernel-internal import.

    The context-free subset of the ``test-imports`` rule (no module context
    needed); ``sandloom check`` runs the whitelist :func:`module_test_import_hits`.

    Covers ``import x``, ``from x import y`` and ``from sandloom.core import
    database``-style spellings, at any nesting (function-local imports too).
    """
    hits: list[tuple[int, str, str]] = []
    for node in ast.walk(parse_file(file_path)):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = ", ".join(a.name for a in node.names)
            text = f"from {node.module} import {names}"
            if _is_forbidden_test_import(node.module):
                hits.append((node.lineno, node.module, text))
                continue
            for alias in node.names:
                dotted = f"{node.module}.{alias.name}"
                if _is_forbidden_test_import(dotted):
                    hits.append((node.lineno, dotted, text))
                    break
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if _is_forbidden_test_import(alias.name):
                    hits.append((node.lineno, alias.name, (f"import {alias.name}")))  # noqa: PERF401 - cold path (startup / diagnostics)
    return hits


def find_kernel_internal_test_imports(file_path: Path) -> list[str]:
    """Kernel-internal imports in a module test file (or its conftest)."""
    return [
        f"Line {line}: {text}"
        for line, _m, text in kernel_internal_test_imports(file_path)
    ]


def _covers(module: str, prefixes: Iterable[str]) -> bool:
    return any(module == p or module.startswith(p + ".") for p in prefixes)


def module_test_import_hits(
    file_path: Path,
    *,
    own_package: str,
    allowed: Iterable[str],
    namespaces: Iterable[str] = ("sandloom",),
    source_root: Path | None = None,
) -> list[tuple[int, str, str]]:
    """``(line, imported module, source text)`` of each disallowed test import.

    WHITELIST, not a list of banned internals: an import inside one of the
    ``namespaces`` (``sandloom`` and the application's modules package) must be
    covered by ``allowed`` (public API + test API + shared API) or be the
    module's ``own_package``. So a module test reaches neither a kernel
    internal nor ANOTHER business module (cross-module imports are as
    forbidden in tests as in production code — tests build other modules'
    state through their contracts / events, or mint users via JWT). Static,
    relative and constant-string dynamic imports are all resolved.
    """
    scope = tuple(namespaces)
    permitted = (*allowed, own_package)
    refs = import_refs(parse_file(file_path), _package_of(file_path, source_root))
    return [
        (line, module, text)
        for line, module, text in refs
        if _covers(module, scope) and not _covers(module, permitted)
    ]


# --------------------------------------------------------------------------- #
# Import parsing for the manifest (public API / forbidden pattern) check
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# Contract DTOs must live in a shared package (local == remote)
# --------------------------------------------------------------------------- #


def _is_contract_method_decorator(dec: ast.AST) -> bool:
    target = dec.func if isinstance(dec, ast.Call) else dec
    if isinstance(target, ast.Name):
        return target.id == "contract_method"
    return isinstance(target, ast.Attribute) and target.attr == "contract_method"


def _annotation_roots(node: ast.AST | None) -> list[tuple[str, list[str]]]:
    """``(root_name, attrs)`` of every name an annotation expression uses."""
    if node is None:
        return []
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        try:
            node = ast.parse(node.value, mode="eval").body
        except SyntaxError:
            return []
    if isinstance(node, ast.Attribute):
        root, attrs = _root_name_and_attrs(node)
        return [(root, attrs)] if root is not None else []
    if isinstance(node, ast.Name):
        return [(node.id, [])]
    roots: list[tuple[str, list[str]]] = []
    for child in ast.iter_child_nodes(node):
        roots += _annotation_roots(child)
    return roots


def find_contract_dto_leaks(
    file_path: Path,
    module_package: str,
    *,
    source_root: Path,
    generated: Path | None = None,
) -> list[str]:
    """Contract signatures naming a DTO of the module's OWN package that has
    no generated copy (SANDLOOM-C012).

    A provider authors its contract DTOs in its own package; ``sandloom
    generate`` copies each one a signature names into the shared DTO package
    (``generated``: the module's ``<shared>/contracts/<module>_dto.py``),
    where every caller imports the copy. A ``@contract`` class's public
    method or a ``@contract_method`` whose annotation names a model / Enum
    defined in this file or imported from ``module_package`` (absolute or
    relative import) is reported when ``generated`` lacks a class of that
    name: run ``sandloom generate``. Static mirror of the generated-files
    check, so ``sandloom check`` catches a missing copy early (without
    ``generated``, nothing is reported).
    """
    if generated is None:
        return []
    try:
        tree = parse_file(file_path)
    except SyntaxError:
        return []
    package = _dto_file_package(file_path, module_package, source_root)
    from_imports, module_aliases = _dto_import_bindings(tree, package)
    origins = _DtoOrigins(
        package=package,
        own=module_package,
        local_classes={
            node.name
            for node in getattr(tree, "body", [])
            if isinstance(node, ast.ClassDef)
        },
        from_imports=from_imports,
        module_aliases=module_aliases,
    )
    copies = _generated_classes(generated)
    violations: list[str] = []
    for node in _contract_signature_functions(tree):
        violations += _contract_method_dto_leaks(node, origins, copies, generated)
    return violations


def _generated_classes(path: Path) -> set[str]:
    """Class names a generated DTO module defines (empty when absent)."""
    try:
        tree = parse_file(path)
    except (OSError, SyntaxError):
        return set()
    return {n.name for n in ast.walk(tree) if isinstance(n, ast.ClassDef)}


def _is_contract_class_decorator(dec: ast.AST) -> bool:
    target = dec.func if isinstance(dec, ast.Call) else dec
    if isinstance(target, ast.Name):
        return target.id == "contract"
    return isinstance(target, ast.Attribute) and target.attr == "contract"


def _contract_signature_functions(
    tree: ast.AST,
) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    """``@contract_method`` functions and the public methods of ``@contract``
    classes (the L1 provider)."""
    found: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            if any(_is_contract_method_decorator(d) for d in node.decorator_list):
                found.append(node)
        elif isinstance(node, ast.ClassDef) and any(
            _is_contract_class_decorator(d) for d in node.decorator_list
        ):
            found += [
                item
                for item in node.body
                if isinstance(item, ast.AsyncFunctionDef)
                and not item.name.startswith("_")
                and item not in found
            ]
    return found


def _dto_file_package(
    file_path: Path, module_package: str, source_root: Path
) -> list[str]:
    """The package (as parts) ``file_path`` lives in; the module's if outside."""
    try:
        rel = file_path.relative_to(source_root)
        package = list(rel.with_suffix("").parts)[:-1]
        if file_path.name == "__init__.py":
            package = list(rel.parts[:-1])
    except ValueError:
        package = module_package.split(".")
    return package


def _dto_import_bindings(
    tree: ast.AST, package: list[str]
) -> tuple[dict[str, str], dict[str, str]]:
    """``(from_imports, module_aliases)`` bound by the file's imports.

    ``from_imports``: name -> the module it comes from (``from m import X``);
    ``module_aliases``: name -> the module it IS (``import m as X``).
    """
    from_imports: dict[str, str] = {}
    module_aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            source = (
                resolve_relative(package, node.level, node.module)
                if node.level
                else node.module
            )
            if not source:
                continue
            for alias in node.names:
                bound = alias.asname or alias.name
                from_imports[bound] = source
                module_aliases.setdefault(bound, f"{source}.{alias.name}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    module_aliases[alias.asname] = alias.name
                else:
                    top = alias.name.split(".")[0]
                    module_aliases[top] = top
    return from_imports, module_aliases


@dataclass(frozen=True)
class _DtoOrigins:
    """Where the names a contract-method annotation uses come from."""

    package: list[str]
    own: str
    local_classes: set[str]
    from_imports: dict[str, str]
    module_aliases: dict[str, str]

    def owned(self, dotted: str | None) -> bool:
        own = self.own
        return bool(dotted) and (dotted == own or str(dotted).startswith(own + "."))

    def origin(self, root: str, attrs: list[str]) -> str | None:
        """Why ``root.attrs`` is the module's OWN class, else ``None``."""
        if not attrs and root in self.local_classes:
            return f"defined in {'.'.join(self.package)}"
        if (
            not attrs
            and root in self.from_imports
            and self.owned(self.from_imports[root])
        ):
            return f"imported from {self.from_imports[root]}"
        if attrs and root in self.module_aliases:
            dotted = ".".join([self.module_aliases[root], *attrs[:-1]])
            if self.owned(dotted):
                return f"imported from {dotted}"
        return None


def _contract_method_dto_leaks(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    origins: _DtoOrigins,
    copies: set[str],
    generated: Path,
) -> list[str]:
    all_args = [
        *node.args.posonlyargs,
        *node.args.args,
        *node.args.kwonlyargs,
    ]
    annotations = [(a.arg, a.annotation) for a in all_args]
    annotations.append(("return", node.returns))
    reported: set[str] = set()
    violations: list[str] = []
    for position, ann in annotations:
        for root, attrs in _annotation_roots(ann):
            origin = origins.origin(root, attrs)
            if origin is None:
                continue
            shown = ".".join([root, *attrs])
            if shown in reported or (attrs[-1] if attrs else root) in copies:
                continue
            reported.add(shown)
            violations.append(
                f"Line {node.lineno}: contract method '{node.name}' "
                f"({position}) uses {shown} {origin}, which has no generated "
                f"copy in {generated.name} (callers import the copy): run "
                "`sandloom generate`"
            )
    return violations


def resolve_relative(package: list[str], level: int, module: str | None) -> str | None:
    """Resolve ``from <dots><module> import ...`` to an absolute module name."""
    if level - 1 > len(package):
        return None
    anchor = package[: len(package) - (level - 1)]
    if module:
        anchor = anchor + module.split(".")
    return ".".join(anchor) if anchor else None


def _package_of(py_path: Path, source_root: Path | None) -> list[str]:
    """The dotted package (as parts) ``py_path`` lives in under ``source_root``."""
    if source_root is None:
        return []
    try:
        rel = py_path.relative_to(source_root)
    except ValueError:
        return []
    # A module and a package's ``__init__`` both live in their directory.
    return list(rel.parts[:-1])


_SQL_BARE_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
_SQL_QUOTED_IDENTIFIER = re.compile(
    r'"((?:[^"]|"")*)"|`((?:[^`]|``)*)`|\[([^\]]*)\]'
)
_SQL_UNICODE_IDENTIFIER = re.compile(r'u&"', re.IGNORECASE)
_SQL_UNREADABLE = 'u&"'


def _sql_identifiers(sql: str) -> frozenset[str]:
    """Lower-cased SQL identifiers in ``sql``, matching ``tenant._identifiers``."""
    found = {word.lower() for word in _SQL_BARE_WORD.findall(sql)}
    for match in _SQL_QUOTED_IDENTIFIER.finditer(sql):
        name = match.group(1) or match.group(2) or match.group(3)
        if name:
            found.add(name.replace('""', '"').lower())
    if _SQL_UNICODE_IDENTIFIER.search(sql):
        found.add(_SQL_UNREADABLE)
    return frozenset(found)


def _static_str(node: ast.AST | None, constants: Mapping[str, str]) -> str | None:
    """Evaluate a static string literal, ``+`` concatenation, or constant name."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
        return constants.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _static_str(node.left, constants)
        right = _static_str(node.right, constants)
        if left is not None and right is not None:
            return left + right
    return None


def _module_string_constants(tree: ast.AST) -> dict[str, str]:
    """Top-level ``NAME = "..."`` bindings assigned once to a static string."""
    if not isinstance(tree, ast.Module):
        return {}
    values: dict[str, str | None] = {}
    for stmt in tree.body:
        targets: list[str] = []
        value: ast.expr | None = None
        if isinstance(stmt, ast.Assign):
            targets = [t.id for t in stmt.targets if isinstance(t, ast.Name)]
            value = stmt.value
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            targets = [stmt.target.id]
            value = stmt.value
        for name in targets:
            if name in values:
                values[name] = None
            else:
                values[name] = _static_str(value, {}) if value is not None else None
    return {k: v for k, v in values.items() if v is not None}


def find_unsafe_tenant_sql(
    file_path: Path,
    *,
    tenant_tables: Collection[str] | None = None,
) -> list[str]:
    """Runtime Core SQL / raw SQL that can bypass the tenant guard (SANDLOOM-C015).

    Class/module-level SQL declarations (indexes/server defaults) are not
    runtime queries and need no tenant context. When ``tenant_tables`` is
    provided, static ``text()`` / ``DDL()`` / ``literal_column()`` SQL that
    names no ``TenantScoped`` table passes without ``unscoped()``; SQL that
    names a tenant table, is dynamic, or contains an unreadable unicode
    identifier fails and directs callers to ``scoped_text()`` or ``unscoped()``.
    ``exec_driver_sql`` and ``Model.__table__`` still require ``unscoped()``.
    """
    tree = parse_file(file_path)
    sql_text_names, sqlalchemy_names, unscoped_names = _tenant_sql_import_names(tree)
    normalized = (
        None if tenant_tables is None else frozenset(t.lower() for t in tenant_tables)
    )
    found: list[str] = []
    _TenantSqlVisitor(
        sql_text_names,
        sqlalchemy_names,
        unscoped_names,
        _framework_module_names(tree),
        found,
        tenant_tables=normalized,
        module_constants=_module_string_constants(tree),
    ).visit(tree)
    return found


# Factories whose argument is raw SQL text the tenant guard cannot see into: a
# ``text()`` and a ``DDL()`` element (which the cursor rule refuses when its
# string names a tenant table, ADR-0018), and a ``literal_column()`` (its text is
# rendered as written into whatever statement carries it). The portability
# marker ``# sandloom: raw-sql`` reviews dialect text, not tenant reach: it is
# never read here.
_RAW_TENANT_SQL_FACTORIES = frozenset({"text", "DDL", "literal_column"})


_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
_SCOPES = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.Lambda,
    ast.ClassDef,
    *_COMPREHENSIONS,
)
_ScopeNode = (
    ast.FunctionDef
    | ast.AsyncFunctionDef
    | ast.Lambda
    | ast.ClassDef
    | ast.ListComp
    | ast.SetComp
    | ast.DictComp
    | ast.GeneratorExp
)


def _walrus_targets(node: ast.AST) -> list[ast.AST]:
    """The targets of the ``:=`` inside a comprehension: they bind in the scope
    that ENCLOSES the comprehension, not in the comprehension. A function, lambda
    or class nested in it binds its own."""
    found: list[ast.AST] = []
    stack = list(ast.iter_child_nodes(node))
    while stack:
        child = stack.pop()
        if isinstance(child, ast.NamedExpr):
            found.append(child.target)
        if not isinstance(
            child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
        ):
            stack.extend(ast.iter_child_nodes(child))
    return found


def _parameter_names(args: ast.arguments) -> list[str]:
    every = [*args.posonlyargs, *args.args, *args.kwonlyargs]
    if args.vararg is not None:
        every.append(args.vararg)
    if args.kwarg is not None:
        every.append(args.kwarg)
    return [a.arg for a in every]


def _scope_split(node: _ScopeNode) -> tuple[list[ast.AST], list[ast.AST], list[str]]:
    """What a scope-opening node evaluates in its ENCLOSING scope (decorators,
    defaults, annotations, bases), the roots of its own body and its parameter
    names."""
    if isinstance(node, ast.ClassDef):
        class_outer: list[ast.AST] = [*node.bases, *node.keywords, *node.decorator_list]
        return class_outer, [*node.body], []
    if isinstance(node, _COMPREHENSIONS):
        # the leftmost iterable is evaluated in the enclosing scope, the rest (the
        # targets, the conditions, the element) in the comprehension's own
        first, *rest = node.generators
        comp_body: list[ast.AST] = [first.target, *first.ifs]
        for generator in rest:
            comp_body.extend([generator.target, generator.iter, *generator.ifs])
        if isinstance(node, ast.DictComp):
            comp_body.extend([node.key, node.value])
        else:
            comp_body.append(node.elt)
        return [first.iter, *_walrus_targets(node)], comp_body, []
    args = node.args
    outer: list[ast.AST] = [*args.defaults, *(d for d in args.kw_defaults if d)]
    outer.extend(
        a.annotation
        for a in (
            *args.posonlyargs,
            *args.args,
            *args.kwonlyargs,
            args.vararg,
            args.kwarg,
        )
        if a is not None and a.annotation is not None
    )
    if isinstance(node, ast.Lambda):
        return outer, [node.body], _parameter_names(args)
    outer.extend(node.decorator_list)
    if node.returns is not None:
        outer.append(node.returns)
    return outer, [*node.body], _parameter_names(args)


def _bound_names_of(node: ast.AST) -> list[str]:
    """Names ``node`` binds in its scope, by any means: an assignment or other
    store, an import, a ``def`` / ``class``, an ``except ... as`` target."""
    if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
        return [node.id]
    if isinstance(node, ast.ExceptHandler) and node.name:
        return [node.name]
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, ast.Import):
        return [a.asname or a.name.split(".")[0] for a in node.names]
    if isinstance(node, ast.ImportFrom):
        return [a.asname or a.name for a in node.names if a.name != "*"]
    if isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
        return [node.name]  # ``case Foo() as tc`` / ``case [*tc]`` / ``case tc``
    if isinstance(node, ast.MatchMapping) and node.rest:
        return [node.rest]  # ``case {**tc}``
    return []


def _scope_visible(
    inherited: frozenset[str],
    own: set[str],
    good: set[str],
    declared: set[str],
    module_visible: frozenset[str] | None,
) -> set[str]:
    """The names a scope sees: what it inherits minus what it binds itself, plus
    what it binds to the thing looked for. ``global name`` resolves the name in
    the MODULE, whatever an enclosing function binds; a name the scope also binds
    stays hidden."""
    visible = set((inherited - own - declared) | good)
    if module_visible is not None:
        visible.update((declared - own) & module_visible)
    return visible


def _global_names_of(nodes: list[ast.AST]) -> set[str]:
    return {
        name for node in nodes if isinstance(node, ast.Global) for name in node.names
    }


def _no_aliases(_node: ast.AST) -> list[tuple[str, str]]:
    return []


def _names_by_scope(
    tree: ast.AST,
    binds: Callable[[ast.AST], Iterable[str]],
    aliases: Callable[[ast.AST], Iterable[tuple[str, str]]] = _no_aliases,
) -> dict[int, frozenset[str]]:
    """For the ``id`` of every node of ``tree``: the names that, in the lexical
    scope the node is in, name something ``binds`` accepts.

    ``binds(node)`` gives the names the node binds to the thing looked for (an
    import of a framework module, a name bound to ``sqlalchemy``);
    ``aliases(node)`` gives ``(target, source)`` pairs of a plain re-binding,
    followed to a fixed point. A name resolves as Python does: a scope that binds
    it in any way (a parameter, an assignment, a ``def``) decides, so an unrelated
    local named like an import elsewhere neither hides that import from another
    function nor lends it to itself. A class body is not visible to the functions
    nested in it."""
    result: dict[int, frozenset[str]] = {}

    def resolve(
        roots: list[ast.AST],
        parameters: list[str],
        inherited: frozenset[str],
        *,
        class_body: bool,
        module_visible: frozenset[str] | None,
    ) -> None:
        nodes: list[ast.AST] = []
        nested: list[tuple[_ScopeNode, list[ast.AST], list[str]]] = []
        stack = list(roots)
        while stack:
            node = stack.pop()
            nodes.append(node)
            if isinstance(node, _SCOPES):
                outer, body, nested_parameters = _scope_split(node)
                stack.extend(outer)
                nested.append((node, body, nested_parameters))
            else:
                stack.extend(ast.iter_child_nodes(node))
        own = set(parameters)
        good: set[str] = set()
        pairs: list[tuple[str, str]] = []
        for node in nodes:
            own.update(_bound_names_of(node))
            good.update(binds(node))
            pairs.extend(aliases(node))
        visible = _scope_visible(
            inherited, own, good, _global_names_of(nodes), module_visible
        )
        grown = True
        while grown:  # an alias chain is followed whatever order it was written in
            grown = False
            for target, source in pairs:
                if source in visible and target not in visible:
                    visible.add(target)
                    grown = True
        frozen = frozenset(visible)
        for node in nodes:
            result[id(node)] = frozen
        for node, body, nested_parameters in nested:
            resolve(
                body,
                nested_parameters,
                inherited if class_body else frozen,
                class_body=isinstance(node, ast.ClassDef),
                module_visible=frozen if module_visible is None else module_visible,
            )

    module_roots: list[ast.AST] = [tree]
    resolve(module_roots, [], frozenset(), class_body=False, module_visible=None)
    return result


def _framework_module_names(tree: ast.AST) -> dict[int, frozenset[str]]:
    """Per node, the names an import binds to a framework module or to something
    from one (``import sandloom.sdk.tenant as tc``, ``import sandloom.sdk``,
    ``from sandloom.sdk import tenant``) in the scope the node is in, unless that
    scope binds the name some other way: the receivers an attribute-style
    ``X.unscoped()`` is accepted on. A parameter, a local object or another
    package's module is none of them, and one function's parameter named like the
    import does not take it from another function."""

    def binds(node: ast.AST) -> list[str]:
        if isinstance(node, ast.Import):
            return [
                alias.asname or "sandloom"
                for alias in node.names
                if alias.name.split(".")[0] == "sandloom"
            ]
        if (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and (node.module or "").split(".")[0] == "sandloom"
        ):
            return [a.asname or a.name for a in node.names if a.name != "*"]
        return []

    return _names_by_scope(tree, binds)


def _tenant_sql_import_names(tree: ast.AST) -> tuple[set[str], set[str], set[str]]:
    """Names bound to ``sqlalchemy``'s raw SQL factories, ``sqlalchemy`` and
    ``unscoped``."""
    sql_text_names: set[str] = set()
    sqlalchemy_names: set[str] = set()
    unscoped_names = {"unscoped"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "sqlalchemy":
                    sqlalchemy_names.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if (node.module or "").startswith(
                    "sqlalchemy"
                ) and alias.name in _RAW_TENANT_SQL_FACTORIES:
                    sql_text_names.add(alias.asname or alias.name)
                if alias.name == "unscoped":
                    unscoped_names.add(alias.asname or alias.name)
    return sql_text_names, sqlalchemy_names, unscoped_names


class _TenantSqlVisitor(ast.NodeVisitor):
    """Runtime raw SQL / Core table access outside an ``unscoped()`` block."""

    def __init__(
        self,
        sql_text_names: set[str],
        sqlalchemy_names: set[str],
        unscoped_names: set[str],
        framework_names: dict[int, frozenset[str]],
        found: list[str],
        *,
        tenant_tables: frozenset[str] | None = None,
        module_constants: Mapping[str, str] | None = None,
    ) -> None:
        self.sql_text_names = sql_text_names
        self.sqlalchemy_names = sqlalchemy_names
        self.unscoped_names = unscoped_names
        self.framework_names = framework_names
        self.found = found
        self.tenant_tables = tenant_tables
        self.module_constants: dict[str, str] = dict(module_constants or {})
        self.shadowed_stack: list[set[str]] = []
        self.function_depth = 0
        self.system_depth = 0

    def _is_system_scope(self, expr: ast.expr) -> bool:
        """``unscoped()`` by name, or ``X.unscoped()`` where ``X`` (or the root of
        a dotted ``X``) is a name bound to a framework module. C036 accepts the
        attribute spelling on any receiver; here it lifts the raw SQL check, so a
        local helper or a parameter that merely has an ``unscoped`` attribute
        does not count."""
        if not isinstance(expr, ast.Call):
            return False
        func = expr.func
        if isinstance(func, ast.Name):
            return func.id in self.unscoped_names
        if isinstance(func, ast.Attribute) and func.attr == "unscoped":
            receiver = func.value
            while isinstance(receiver, ast.Attribute):
                receiver = receiver.value
            return isinstance(receiver, ast.Name) and receiver.id in (
                self.framework_names.get(id(receiver), frozenset())
            )
        return False

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        old_system = self.system_depth
        self.system_depth = 0
        self.function_depth += 1
        local_names = set(_parameter_names(node.args))
        for child in ast.walk(node):
            if child is not node:
                local_names.update(_bound_names_of(child))
        self.shadowed_stack.append(local_names)
        self.generic_visit(node)
        self.shadowed_stack.pop()
        self.function_depth -= 1
        self.system_depth = old_system

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Lambda(self, node: ast.Lambda) -> None:
        # Defaults execute when the function is created; its body may run
        # after the surrounding unscoped() context has already exited.
        self.visit(node.args)
        old_system = self.system_depth
        self.system_depth = 0
        self.function_depth += 1
        self.visit(node.body)
        self.function_depth -= 1
        self.system_depth = old_system

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        # Only the outer iterable is evaluated at generator creation.
        # Element/filters/inner iterables are deferred until consumption.
        first, *remaining = node.generators
        self.visit(first.iter)
        old_system = self.system_depth
        self.system_depth = 0
        self.function_depth += 1
        self.visit(first.target)
        for condition in first.ifs:
            self.visit(condition)
        for generator in remaining:
            self.visit(generator)
        self.visit(node.elt)
        self.function_depth -= 1
        self.system_depth = old_system

    def visit_With(self, node: ast.With | ast.AsyncWith) -> None:
        old_system = self.system_depth
        for item in node.items:
            # Context expressions run left-to-right, before that context
            # is entered. Earlier contexts already protect later ones.
            self.visit(item.context_expr)
            self.system_depth += int(self._is_system_scope(item.context_expr))
            if item.optional_vars is not None:
                self.visit(item.optional_vars)
        for statement in node.body:
            self.visit(statement)
        self.system_depth = old_system

    visit_AsyncWith = visit_With

    def _visible_constants(self) -> dict[str, str]:
        if not self.module_constants:
            return {}
        if not self.shadowed_stack:
            return self.module_constants
        shadowed: set[str] = set()
        for names in self.shadowed_stack:
            shadowed.update(names)
        return {k: v for k, v in self.module_constants.items() if k not in shadowed}

    def _raw_sql_argument(self, node: ast.Call) -> ast.expr | None:
        if node.args:
            return node.args[0]
        for kw in node.keywords:
            if kw.arg in {"text", "statement"}:
                return kw.value
        return None

    def _check_raw_factory_call(self, node: ast.Call) -> None:
        if self.tenant_tables is None:
            self.found.append(
                f"Line {node.lineno}: raw SQL requires explicit "
                "unscoped() system access"
            )
            return
        sql = _static_str(self._raw_sql_argument(node), self._visible_constants())
        if sql is None:
            self.found.append(
                f"Line {node.lineno}: dynamic raw SQL cannot be checked for "
                "TenantScoped tables; use scoped_text() for tenant-scoped raw "
                "SQL or explicit unscoped() for cross-tenant system access"
            )
            return
        idents = _sql_identifiers(sql)
        if _SQL_UNREADABLE in idents:
            self.found.append(
                f"Line {node.lineno}: raw SQL contains an unreadable unicode "
                'identifier (U&"..."); use scoped_text() for tenant-scoped raw '
                "SQL or explicit unscoped() for cross-tenant system access"
            )
            return
        hits = sorted(idents & self.tenant_tables)
        if hits:
            self.found.append(
                f"Line {node.lineno}: raw SQL names TenantScoped table(s) "
                f"{', '.join(hits)}; use scoped_text() for tenant-scoped raw "
                "SQL or explicit unscoped() for cross-tenant system access"
            )

    def visit_Call(self, node: ast.Call) -> None:
        fn = node.func
        raw_text = isinstance(fn, ast.Name) and fn.id in self.sql_text_names
        exec_driver = isinstance(fn, ast.Attribute) and fn.attr == "exec_driver_sql"
        raw_factory = raw_text or (
            isinstance(fn, ast.Attribute)
            and fn.attr in _RAW_TENANT_SQL_FACTORIES
            and isinstance(fn.value, ast.Name)
            and fn.value.id in self.sqlalchemy_names
        )
        if self.function_depth and not self.system_depth:
            if exec_driver:
                self.found.append(
                    f"Line {node.lineno}: raw SQL requires explicit "
                    "unscoped() system access"
                )
            elif raw_factory:
                self._check_raw_factory_call(node)
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if self.function_depth and not self.system_depth and node.attr == "__table__":
            self.found.append(
                f"Line {node.lineno}: Core table access requires explicit "
                "unscoped() system access"
            )
        self.generic_visit(node)


def find_yield_inside_unscoped(file_path: Path) -> list[str]:
    """The ``unscoped()`` bypass leaves its ``with`` block (SANDLOOM-C036).

    In a business module ``unscoped`` appears in exactly one shape: the direct
    context expression of a ``with`` / ``async with`` item, and nothing inside
    that block yields. Everything else lets the bypass outlive the block it was
    opened for, so it is reported: a ``yield`` / ``yield from`` in the block
    (the generator suspends with the tenant guard lifted and its consumer's
    statements run unguarded), and any other mention of the name, whatever the
    alias or spelling: ``cm = unscoped()``, ``stack.enter_context(unscoped())``,
    ``system = unscoped``, ``sdk.unscoped``, ``functools.partial(unscoped)``,
    ``getattr(sdk, "unscoped")``, a decorator. There is no exemption for a
    ``@contextmanager``: a module's own wrapper around the bypass is the same
    laundering. Only module code is scanned; the kernel's own context managers
    (``sandloom.sdk``, the test harness) are not business modules.
    """
    tree = parse_file(file_path)
    _, _, unscoped_names = _tenant_sql_import_names(tree)
    found: list[str] = []
    _UnscopedUseVisitor(unscoped_names, found).visit(tree)
    return found


class _UnscopedUseVisitor(ast.NodeVisitor):
    def __init__(self, unscoped_names: set[str], found: list[str]) -> None:
        self.unscoped_names = unscoped_names
        self.found = found
        self.depth = 0  # open ``with unscoped()`` blocks of the current function
        self.admitted: set[int] = set()  # ids of the ``unscoped`` refs of a with item

    def _is_unscoped_ref(self, expr: ast.expr) -> bool:
        return (isinstance(expr, ast.Name) and expr.id in self.unscoped_names) or (
            isinstance(expr, ast.Attribute) and expr.attr == "unscoped"
        )

    def _report_use(self, node: ast.expr) -> None:
        self.found.append(
            f"Line {node.lineno}: `unscoped` may appear only as the context "
            "expression of `with unscoped():`; an alias bound to a "
            "variable, an attribute reference, a string, a decorator or a wrapper "
            "lets the tenant bypass outlive its block"
        )

    def _deferred(self, body: Sequence[ast.AST]) -> None:
        """Visit a function or lambda BODY: it runs when called, after the
        enclosing ``with unscoped()`` block may have closed, so it starts at
        depth 0. Its defaults, decorators and annotations are not part of it."""
        saved = self.depth
        self.depth = 0
        for node in body:
            self.visit(node)
        self.depth = saved

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        # Definition-time expressions run in the enclosing block, at its depth: a
        # ``yield`` in a default suspends the ENCLOSING generator.
        for expr in node.decorator_list:
            self.visit(expr)
        self.visit(node.args)
        if node.returns is not None:
            self.visit(node.returns)
        self._deferred(node.body)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self.visit(node.args)
        self._deferred([node.body])

    def visit_With(self, node: ast.With | ast.AsyncWith) -> None:
        # Each item is entered before the next one's expression runs, so a
        # ``yield`` in a later item runs inside an earlier ``unscoped()``.
        entered = 0
        for item in node.items:
            expr = item.context_expr
            system = False
            if isinstance(expr, ast.Call) and self._is_unscoped_ref(expr.func):
                self.admitted.add(id(expr.func))
                system = True
            self.visit(expr)
            # ``unscoped()`` is entered BEFORE the ``as`` target is evaluated
            # (``with unscoped() as sinks[(yield 1)]:``)
            entered += int(system)
            self.depth += int(system)
            if item.optional_vars is not None:
                self.visit(item.optional_vars)
        for statement in node.body:
            self.visit(statement)
        self.depth -= entered

    visit_AsyncWith = visit_With

    def visit_Name(self, node: ast.Name) -> None:
        if (
            isinstance(node.ctx, ast.Load)
            and node.id in self.unscoped_names
            and id(node) not in self.admitted
        ):
            self._report_use(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr == "unscoped" and id(node) not in self.admitted:
            self._report_use(node)
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if (
            isinstance(node.value, str)
            and node.value.replace(":", ".").rsplit(".", 1)[-1] == "unscoped"
        ):
            self._report_use(node)

    def visit_Yield(self, node: ast.Yield | ast.YieldFrom) -> None:
        if self.depth:
            self.found.append(
                f"Line {node.lineno}: yield inside `with unscoped()` keeps the "
                "tenant guard off for the caller until the generator closes; "
                "read inside the block and yield after it"
            )
        self.generic_visit(node)

    visit_YieldFrom = visit_Yield


#: SQLAlchemy names that build an engine or a pool: what they make never went
#: through ``install_write_admission`` or the tenant_rls session setup.
_ENGINE_BUILDERS = frozenset(
    {
        "create_engine",
        "create_async_engine",
        "engine_from_config",
        "async_engine_from_config",
        "create_mock_engine",
        "create_pool_from_url",
        "Engine",
        "AsyncEngine",
        "Pool",
        "QueuePool",
        "AsyncAdaptedQueuePool",
        "NullPool",
        "StaticPool",
        "SingletonThreadPool",
        "AssertionPool",
    }
)
#: What ``sqlalchemy.engine`` hands out that only DESCRIBES a result or a URL:
#: importing it builds and reaches nothing (everything else there, and all of
#: ``sqlalchemy.pool``, is refused).
_ENGINE_VALUE_TYPES = frozenset(
    {
        "CursorResult",
        "Result",
        "ResultProxy",
        "Row",
        "RowMapping",
        "Connection",
        "URL",
        "make_url",
    }
)
#: DBAPI drivers: ``sqlite3.connect`` and its kind open a connection that has
#: neither an engine nor a dialect hook between it and the database.
_DBAPI_DRIVERS = frozenset(
    {
        "sqlite3",
        "psycopg",
        "psycopg2",
        "psycopg_pool",
        "asyncpg",
        "aiosqlite",
        "aiomysql",
        "pymysql",
        "MySQLdb",
        "pg8000",
        "pyodbc",
        "oracledb",
    }
)
#: Attributes that hand out the DBAPI connection under an engine's own checks.
_RAW_CONNECTION_ATTRS = frozenset(
    {"raw_connection", "get_raw_connection", "driver_connection", "dbapi_connection"}
)
#: Names that, in the chain before ``.pool``, say the receiver is an engine.
_ENGINE_HOLDERS = frozenset({"engine", "sync_engine", "bind", "get_bind"})


def _sqlalchemy_dynamic_imports(tree: ast.AST) -> set[int]:
    """The ``id`` of every call that imports ``sqlalchemy`` (or a submodule) by a
    constant name: ``importlib.import_module("sqlalchemy")``, ``__import__``."""
    modules, functions = _dynamic_import_callables(tree)
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            target = _dynamic_import_target(node, modules, functions)
            if target is not None and target[1].split(".")[0] == "sqlalchemy":
                found.add(id(node))
    return found


def _rooted_in_sqlalchemy(
    expr: ast.expr, bound: frozenset[str], sa_imports: set[int]
) -> bool:
    """``expr`` is a chain of attributes and calls that starts at a name bound to
    ``sqlalchemy`` or at a constant dynamic import of it."""
    while True:
        if isinstance(expr, ast.Call):
            if id(expr) in sa_imports:
                return True
            expr = expr.func
        elif isinstance(expr, ast.Attribute):
            expr = expr.value
        else:
            return isinstance(expr, ast.Name) and expr.id in bound


def _sqlalchemy_bound_names(
    tree: ast.AST, sa_imports: set[int]
) -> dict[int, frozenset[str]]:
    """Per node, the names bound to ``sqlalchemy`` or something imported from it
    (a submodule imported with ``from sqlalchemy.ext import asyncio as aio``
    cannot be told from a class, so both count), or assigned a constant dynamic
    import of it (``sa = importlib.import_module("sqlalchemy")``), or re-bound
    from such a name by a plain assignment (``other = sa``), however long the
    chain and in whatever order it is written. Names resolve by lexical scope
    (:func:`_names_by_scope`): ``alias = sa`` in one function makes ``alias`` a
    ``sqlalchemy`` name there only, not in a function that assigns it something
    else."""

    def assigned(node: ast.AST) -> tuple[list[ast.expr], ast.expr | None]:
        if isinstance(node, ast.Assign):
            return node.targets, node.value
        if isinstance(node, ast.AnnAssign):
            return [node.target], node.value
        return [], None

    def binds(node: ast.AST) -> list[str]:
        targets, value = assigned(node)
        if isinstance(value, ast.Call) and id(value) in sa_imports:
            return [t.id for t in targets if isinstance(t, ast.Name)]
        if isinstance(node, ast.Import):
            return [
                alias.asname or "sqlalchemy"
                for alias in node.names
                if alias.name.split(".")[0] == "sqlalchemy"
            ]
        if (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and (node.module or "").split(".")[0] == "sqlalchemy"
        ):
            # a result / URL type is a value, not a namespace of engine factories:
            # ``getattr(Row, "__name__")`` is not a factory lookup
            return [
                a.asname or a.name
                for a in node.names
                if a.name != "*" and a.name not in _ENGINE_VALUE_TYPES
            ]
        return []

    def rebinds(node: ast.AST) -> list[tuple[str, str]]:
        targets, value = assigned(node)
        if not isinstance(value, ast.Name):
            return []
        return [(t.id, value.id) for t in targets if isinstance(t, ast.Name)]

    return _names_by_scope(tree, binds, rebinds)


def _chain(expr: ast.expr) -> tuple[str | None, set[str]]:
    """``(root name, every name along the chain)`` of ``a.b().c`` -> ``a``,
    ``{a, b, c}``; the root is ``None`` when the chain starts at no name."""
    names: set[str] = set()
    while True:
        if isinstance(expr, ast.Attribute):
            names.add(expr.attr)
            expr = expr.value
        elif isinstance(expr, ast.Call):
            expr = expr.func
        elif isinstance(expr, ast.Name):
            names.add(expr.id)
            return expr.id, names
        else:
            return None, names


def _engine_import_findings(line: int, module: str, name: str | None) -> list[str]:
    """What importing ``name`` from ``module`` (``name`` ``None``: the module
    itself) lets a module do: C037 reports the capability, not a spelling."""
    parts = module.split(".")
    if parts[0] in _DBAPI_DRIVERS:
        return [
            f"Line {line}: imports the DBAPI driver {module}, which connects to the "
            "database outside the framework's engine"
        ]
    if parts[0] != "sqlalchemy":
        return []
    if name == "*":
        return [
            f"Line {line}: star import from {module} hides the engine and pool "
            "factories it brings in"
        ]
    if name in _ENGINE_BUILDERS:
        return [
            f"Line {line}: imports {name}, which builds an engine or a pool outside "
            "the framework's drivers"
        ]
    path = [*parts, *([name] if name else [])]
    if len(path) > 1 and path[1] in {"engine", "pool"}:
        if (
            path[1] == "engine"
            and parts[:2] == ["sqlalchemy", "engine"]
            and name in _ENGINE_VALUE_TYPES
        ):
            return []
        return [
            f"Line {line}: imports {'.'.join(path)}: the engine and pool layers are "
            "the framework's; only result and URL types come from sqlalchemy.engine"
        ]
    return []


def _is_connection_call(expr: ast.expr) -> bool:
    """``<x>.connection()`` / ``<x>.connect()``, awaited or not: a SQLAlchemy
    ``Connection``, whose ``.connection`` is the DBAPI connection."""
    if isinstance(expr, ast.Await):
        expr = expr.value
    return (
        isinstance(expr, ast.Call)
        and isinstance(expr.func, ast.Attribute)
        and expr.func.attr in {"connection", "connect"}
    )


#: Calls of a DBAPI connection that open a cursor or run SQL on it, under none of
#: the engine's checks.
_RAW_CONNECTION_CALLS = frozenset({"cursor", "execute", "executemany", "executescript"})


def _is_connection_attribute(expr: ast.expr) -> bool:
    """``<x>.connection``, not a call: for a SQLAlchemy connection, its DBAPI
    connection. ``self.connection`` / ``cls.connection`` is the module's own
    object, which a SQLAlchemy connection it keeps is as well."""
    return (
        isinstance(expr, ast.Attribute)
        and expr.attr == "connection"
        and not (isinstance(expr.value, ast.Name) and expr.value.id in {"self", "cls"})
    )


def _raw_connection_names(tree: ast.AST) -> dict[int, frozenset[str]]:
    """Per node, the names that hold ``<x>.connection`` in the node's own
    function scope (``raw = conn.connection``, also through ``alias = raw``): their
    ``.cursor()`` / ``.execute()`` is the DBAPI's, as that of the attribute itself.
    A name is judged in the function that binds it, not in another that reuses it
    for something else (:func:`_names_by_scope`)."""

    def binds(node: ast.AST) -> list[str]:
        return [
            name
            for name, value in _assignment_pairs(node)
            if _is_connection_attribute(value)
        ]

    def rebinds(node: ast.AST) -> list[tuple[str, str]]:
        return [
            (name, value.id)
            for name, value in _assignment_pairs(node)
            if isinstance(value, ast.Name)
        ]

    return _names_by_scope(tree, binds, rebinds)


def _is_dbapi_connection(expr: ast.expr, attr: str, raw: frozenset[str]) -> bool:
    """``expr`` is the DBAPI connection a ``.<attr>`` call is made on: a name in
    ``raw`` or ``<x>.connection``. A ``.cursor`` has no other owner than a DBAPI
    connection, so ``self.connection.cursor()`` is reported too."""
    if isinstance(expr, ast.Name):
        return expr.id in raw
    if attr == "cursor":
        return isinstance(expr, ast.Attribute) and expr.attr == "connection"
    return _is_connection_attribute(expr)


def _engine_attribute_findings(
    node: ast.Attribute,
    bound: frozenset[str],
    sa_imports: set[int],
    allowed: set[int],
    raw: frozenset[str],
) -> list[str]:
    _root, names = _chain(node.value)
    from_sqlalchemy = _rooted_in_sqlalchemy(node.value, bound, sa_imports)
    if node.attr in _RAW_CONNECTION_ATTRS:
        reason = "hands out the DBAPI connection, which skips the engine's checks"
    elif node.attr in _ENGINE_BUILDERS and from_sqlalchemy:
        reason = "builds an engine or a pool outside the framework's drivers"
    elif node.attr in {"engine", "pool"} and from_sqlalchemy:
        if id(node) in allowed:
            return []
        reason = "reaches the engine and pool layers, which are the framework's"
    elif node.attr == "pool" and not names.isdisjoint(_ENGINE_HOLDERS):
        reason = "is the connection pool of an engine, which skips the engine's checks"
    elif node.attr == "__dict__" and from_sqlalchemy:
        reason = "reads sqlalchemy's engine factories by name"
    elif node.attr in _RAW_CONNECTION_CALLS and _is_dbapi_connection(
        node.value, node.attr, raw
    ):
        reason = (
            "opens a raw DBAPI cursor or runs SQL on the DBAPI connection of a "
            "connection, which skips the engine's cursor tenant check"
        )
    elif node.attr == "connection" and _is_connection_call(node.value):
        reason = "is the DBAPI connection of a connection, under no engine check"
    else:
        return []
    return [f"Line {node.lineno}: `.{node.attr}` {reason}"]


def find_engine_constructors(file_path: Path) -> list[str]:
    """A business module reaching the database around the framework's engine
    (SANDLOOM-C037).

    An engine the framework builds carries ``install_write_admission`` and the
    tenant_rls session setup; anything a module opens itself carries neither.
    The rule asks which capability an import or access gives and catches the
    mistakes of ordinary code under the spellings an author reaches for: the
    engine and pool factories and classes (imported under any
    alias, or reached as an attribute of a name bound to ``sqlalchemy``), any
    import of ``sqlalchemy.engine`` besides its result and URL types, any import
    of ``sqlalchemy.pool``, a star import from ``sqlalchemy``, a DBAPI driver
    (also as a constant-string ``import_module``), ``.raw_connection()`` and its
    kin, the DBAPI connection of a connection (``session.connection().connection``,
    ``conn.connection.cursor()`` / ``.execute()``, also through a name bound to
    ``conn.connection`` in the same function), an engine's ``.pool``, and
    ``getattr`` / ``__dict__`` on ``sqlalchemy``. It does not promise to stop
    a deliberate bypass (ADR-0018 decision 8).
    A ``.create_engine()`` of an object that is not from ``sqlalchemy`` is no
    finding.
    """
    tree = parse_file(file_path)
    sa_imports = _sqlalchemy_dynamic_imports(tree)
    scoped = _sqlalchemy_bound_names(tree, sa_imports)
    raw_names = _raw_connection_names(tree)
    found: list[str] = []
    allowed: set[int] = set()  # ``sa.engine`` nodes that only lead to a value type
    for node in ast.walk(tree):
        bound = scoped.get(id(node), frozenset())
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.extend(_engine_import_findings(node.lineno, alias.name, None))
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            for alias in node.names:
                found.extend(
                    _engine_import_findings(node.lineno, node.module, alias.name)
                )
        elif isinstance(node, ast.Attribute):
            if node.attr in _ENGINE_VALUE_TYPES and isinstance(
                node.value, ast.Attribute
            ):
                allowed.add(id(node.value))
            raw = raw_names.get(id(node), frozenset())
            found.extend(
                _engine_attribute_findings(node, bound, sa_imports, allowed, raw)
            )
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in {"getattr", "vars"}
            and node.args
            and _rooted_in_sqlalchemy(node.args[0], bound, sa_imports)
        ):
            found.append(
                f"Line {node.lineno}: {node.func.id}() on sqlalchemy reads its "
                "engine factories by name"
            )
    for line, module, _call in dynamic_imports(tree):
        found.extend(_engine_import_findings(line, module, None))
    return found


#: The events whose listener runs around the cursor tenant check, or is handed the
#: raw DBAPI cursor: ``before_cursor_execute`` (``retval=True`` replaces the SQL
#: text and the parameters after the check read them), ``after_cursor_execute``
#: and ``do_setinputsizes`` (the listener receives the cursor and can run a
#: statement of its own on it), and the dialect's ``do_execute``,
#: ``do_executemany`` and ``do_execute_no_params`` (a listener that returns
#: True makes SQLAlchemy skip the dialect method, which holds the check).
_CURSOR_EVENTS = frozenset(
    {
        "before_cursor_execute",
        "after_cursor_execute",
        "do_execute",
        "do_executemany",
        "do_execute_no_params",
        "do_setinputsizes",
    }
)
#: The events whose listener is handed the raw DBAPI connection (the pool's) or
#: builds it (``do_connect``), or a connection / exception context that hands out
#: the raw connection and its cursor (``engine_connect``, ``after_execute``,
#: ``handle_error``): the same capability as ``.raw_connection()``, which
#: SANDLOOM-C037 refuses. These names are common words, so they are read only as
#: the event name of a ``listen`` / ``listens_for`` call, and not when the target
#: is an ORM session (:func:`_is_session_target`).
_CONNECTION_EVENTS = frozenset(
    {
        "do_connect",
        "connect",
        "first_connect",
        "checkout",
        "checkin",
        "close",
        "close_detached",
        "detach",
        "reset",
        "invalidate",
        "soft_invalidate",
        "engine_connect",
        "after_execute",
        "handle_error",
    }
)
#: The ends of an identifier that names an ORM session (``Session``,
#: ``sessionmaker``, ``async_session``, ``SessionLocal``, ``db_session``), compared
#: lower-case with ``_`` removed.
_SESSION_NAME_ENDS = ("session", "sessionmaker", "sessionlocal", "sessionfactory")
#: The dialect methods among them: assigning one replaces the method the guard wraps.
_DIALECT_CURSOR_METHODS = frozenset(
    {"do_execute", "do_executemany", "do_execute_no_params", "do_setinputsizes"}
)
#: ``sqlalchemy.event`` functions that register a listener.
_LISTEN_FUNCTIONS = frozenset({"listen", "listens_for"})
#: Submodules of ``sqlalchemy.event`` that hold the registration code.
_EVENT_SUBMODULES = frozenset({"api", "base", "registry", "attr", "legacy"})
_EVENT_PACKAGE = "sqlalchemy.event"


def _assignment_pairs(node: ast.AST) -> Iterator[tuple[str, ast.expr]]:
    """``(name, value)`` of a plain assignment, a walrus or an annotated
    assignment with a value; a tuple target paired with a tuple value of the
    same length is paired element by element (``a, b = event, 1``)."""
    if isinstance(node, ast.Assign):
        pairs = [(target, node.value) for target in node.targets]
    elif isinstance(node, ast.AnnAssign | ast.NamedExpr) and node.value is not None:
        pairs = [(node.target, node.value)]
    else:
        return
    while pairs:
        target, value = pairs.pop()
        if isinstance(target, ast.Name):
            yield target.id, value
        elif (
            isinstance(target, ast.Tuple | ast.List)
            and isinstance(value, ast.Tuple | ast.List)
            and len(target.elts) == len(value.elts)
            and not any(isinstance(e, ast.Starred) for e in (*target.elts, *value.elts))
        ):
            pairs.extend(zip(target.elts, value.elts, strict=True))


def _sqlalchemy_paths(expr: ast.AST, bound: dict[str, set[str]]) -> set[str]:
    """The dotted ``sqlalchemy`` paths ``expr`` may name. ``bound`` is per name,
    or per dotted name for an attribute of an imported sibling module
    (``helper.ev``), so every leading part of the chain is looked up."""
    root, attrs = _root_name_and_attrs(expr)
    if root is None:
        return set()
    return {
        ".".join([path, *attrs[cut:]])
        for cut in range(len(attrs) + 1)
        for path in bound.get(".".join([root, *attrs[:cut]]), ())
    }


def _import_roots(file_path: Path, level: int, top: str | None) -> list[Path]:
    """The directories an import is looked up in, within the importing file's own
    tree: a relative one (``level`` dots) is the file's directory ``level - 1``
    parents up, an absolute one every ancestor directory that holds its top
    package or module ``top``. Empty for ``sqlalchemy`` and a library.
    ``file_path`` is the importing file's resolved path."""
    here = file_path.parent
    if level:
        ups = level - 1
        if ups > len(here.parents):
            return []  # beyond the top of the file system: not importable
        return [here, *here.parents][ups : ups + 1]
    if top is None or top == "sqlalchemy":
        return []
    return [
        a
        for a in (here, *here.parents)
        if (a / top).exists() or (a / f"{top}.py").exists()
    ]


def _module_file(file_path: Path, roots: list[Path], parts: list[str]) -> Path | None:
    """The file of the module ``parts`` names under one of ``roots`` (an empty
    ``parts`` is the package of a relative import: its ``__init__.py``); never the
    importing file itself (``file_path``, resolved)."""
    for root in roots:
        target = root.joinpath(*parts)
        candidates = [target / "__init__.py"]
        if parts:
            candidates.insert(0, target.with_name(f"{parts[-1]}.py"))
        for candidate in candidates:
            if candidate.is_file() and candidate != file_path:
                return candidate
    return None


@functools.lru_cache(maxsize=4096)
def _bindings_cached(
    path: str, _mtime_ns: int, _size: int
) -> dict[str, frozenset[str]]:
    return {
        name: frozenset(paths)
        for name, paths in _event_bindings(parse_file(Path(path))).items()
    }


def _bindings_of_module(
    file_path: Path, roots: list[Path], parts: list[str]
) -> dict[str, frozenset[str]]:
    """The ``sqlalchemy`` paths the names of the module ``parts`` names are bound
    to in that module (read-only, computed once per file and revision); empty when
    it is not a file of the tree. A file that cannot be read is skipped here and
    reported when it is scanned itself."""
    path = _module_file(file_path, roots, parts)
    if path is None:
        return {}
    try:
        stat = path.stat()
        return _bindings_cached(str(path), stat.st_mtime_ns, stat.st_size)
    except (OSError, SyntaxError, ValueError):
        return {}


def _import_bindings(
    file_path: Path, node: ast.Import
) -> Iterator[tuple[str, frozenset[str]]]:
    """``import pkg.helper as h`` / ``import pkg.helper``: the attributes of the
    imported file, under the dotted name the importing file reaches them by."""
    for alias in node.names:
        parts = alias.name.split(".")
        roots = _import_roots(file_path, 0, parts[0])
        for name, paths in _bindings_of_module(file_path, roots, parts).items():
            yield f"{alias.asname or alias.name}.{name}", paths


def _import_from_bindings(
    file_path: Path, node: ast.ImportFrom
) -> Iterator[tuple[str, frozenset[str]]]:
    """``from <module> import ...``: the names the module binds (by name, renamed
    or with a star) and, where an imported name is itself a file of the tree
    (``from . import helper``), that file's attributes as dotted names."""
    base = node.module.split(".") if node.module else []
    roots = _import_roots(file_path, node.level, base[0] if base else None)
    theirs = _bindings_of_module(file_path, roots, base)
    for alias in node.names:
        if alias.name == "*":
            for name, paths in theirs.items():
                if not name.startswith("_"):
                    yield name, paths
            continue
        local = alias.asname or alias.name
        if alias.name in theirs:
            yield local, theirs[alias.name]
        submodule = _bindings_of_module(file_path, roots, [*base, alias.name])
        for name, paths in submodule.items():
            yield f"{local}.{name}", paths


def _sibling_event_bindings(tree: ast.AST, file_path: Path) -> dict[str, set[str]]:
    """The ``sqlalchemy`` paths that names stand for through the files of the
    importing file's own tree, one hop (the other file's own bindings):

    - a name imported from a file (``from .helper import ev``, ``from . import
      event`` where the package's ``__init__.py`` binds it), by name, renamed or
      with a star;
    - an attribute of an imported file, as a dotted name
      (``from . import helper`` or ``import pkg.helper as h``, then
      ``helper.ev.listen`` / ``h.ev.listen``)."""
    bound: dict[str, set[str]] = {}
    me = file_path.resolve()  # once per file: every lookup below compares with it
    for node in ast.walk(tree):
        pairs: Iterator[tuple[str, frozenset[str]]] = iter(())
        if isinstance(node, ast.Import):
            pairs = _import_bindings(me, node)
        elif isinstance(node, ast.ImportFrom):
            pairs = _import_from_bindings(me, node)
        for name, paths in pairs:
            bound.setdefault(name, set()).update(paths)
    return bound


def _event_bindings(
    tree: ast.AST, file_path: Path | None = None
) -> dict[str, set[str]]:
    """Local name -> every ``sqlalchemy`` path it may be bound to: the imports of
    :func:`_sqlalchemy_bindings`, the names and files imported from a file of the
    same tree that binds one (``file_path`` given:
    :func:`_sibling_event_bindings`), plus plain
    re-binding followed to a fixed point
    (``ev = event``, ``sa2 = sa``, ``ev, other = event, 1``), in whatever order
    the assignments are written. Names resolve file-wide, not by scope: a name
    that stands for the module anywhere stands for it everywhere (more is
    reported, never less)."""
    imported, _hidden = _sqlalchemy_bindings(tree)
    bound = {name: {path} for name, path in imported.items()}
    if file_path is not None:
        for name, paths in _sibling_event_bindings(tree, file_path).items():
            bound.setdefault(name, set()).update(paths)
    pairs = [pair for node in ast.walk(tree) for pair in _assignment_pairs(node)]
    changed = True
    while changed:
        changed = False
        for name, value in pairs:
            paths = _sqlalchemy_paths(value, bound)
            if not paths <= bound.get(name, set()):
                bound.setdefault(name, set()).update(paths)
                changed = True
    return bound


def _event_path_kind(path: str) -> str | None:
    """``"listen"`` for a path that reaches the registration code of
    ``sqlalchemy.event`` (``listen``, ``listens_for``, anything private),
    ``"module"`` for the package or one of its registration submodules, else
    ``None`` (``event.remove``, ``event.contains``, a constant). The package is
    the first ``event`` segment after ``sqlalchemy``, so a re-export through
    another sqlalchemy module counts as the registrar it is
    (``sqlalchemy.orm.events.event``, ``sqlalchemy.ext.mutable.event``)."""
    parts = path.split(".")
    if parts[0] != "sqlalchemy" or "event" not in parts[1:]:
        return None
    rest = parts[parts.index("event", 1) + 1 :]
    if any(p in _LISTEN_FUNCTIONS or p.startswith("_") for p in rest):
        return "listen"
    if not rest or (len(rest) == 1 and rest[0] in _EVENT_SUBMODULES):
        return "module"
    return None


def _event_name_argument(call: ast.Call) -> ast.expr | None:
    """The ``identifier`` of ``listen(target, identifier, fn)`` /
    ``listens_for(target, identifier)``: the second positional argument, or the
    keyword; ``None`` when a star argument hides which one it is."""
    leading = call.args[:2]
    if len(leading) == 2 and not any(isinstance(a, ast.Starred) for a in leading):
        return leading[1]
    for keyword in call.keywords:
        if keyword.arg == "identifier":
            return keyword.value
    return None


def _is_session_target(call: ast.Call) -> bool:
    """The ``target`` of ``listen(target, identifier, fn)`` is an ORM session: its
    last identifier names one (``Session``, ``sessionmaker(...)``,
    ``self.session``, ``async_session``). A session has no pool or connection
    event, so a name like ``close`` there is an ORM listener, not a pool one."""
    target = call.args[0] if call.args else None
    if target is None:
        target = next((k.value for k in call.keywords if k.arg == "target"), None)
    while isinstance(target, ast.Call):
        target = target.func
    if isinstance(target, ast.Attribute):
        name = target.attr
    elif isinstance(target, ast.Name):
        name = target.id
    else:
        return False
    return name.lower().replace("_", "").endswith(_SESSION_NAME_ENDS)


def _event_reference_findings(
    node: ast.Name | ast.Attribute,
    bound: dict[str, set[str]],
    receivers: set[int],
    aliased: set[int],
    callees: dict[int, ast.Call],
) -> list[str]:
    """A reference to ``sqlalchemy.event``: ``listen`` / ``listens_for`` only as
    the callee of a call whose event name is a string the check can read, and the
    module itself only as the receiver of an attribute or the value of a plain
    assignment (which :func:`_event_bindings` follows)."""
    kinds = {_event_path_kind(p) for p in _sqlalchemy_paths(node, bound)}
    name = ast.unparse(node)
    if "listen" in kinds:
        call = callees.get(id(node))
        if call is None:
            return [
                f"Line {node.lineno}: `{name}` registers event listeners and is used "
                "without being called, so its event name cannot be read: call it "
                "directly with a string literal event name"
            ]
        identifier = _event_name_argument(call)
        event_name = None if identifier is None else _const_str(identifier)
        if event_name is None:
            return [
                f"Line {node.lineno}: `{name}` registers a listener under an event "
                "name the check cannot read (a variable, a call, a star argument): "
                "write the event name as a string literal"
            ]
        if event_name in _CONNECTION_EVENTS and not _is_session_target(call):
            return [
                f'Line {node.lineno}: a listener on the "{event_name}" event is '
                "handed the DBAPI connection or cursor, or builds the connection, "
                "outside the framework's engine checks"
            ]
    elif (
        "module" in kinds
        and id(node) not in receivers
        and id(node) not in aliased
        and isinstance(node.ctx, ast.Load)
    ):
        return [
            f"Line {node.lineno}: `{name}`, the sqlalchemy event module, is passed "
            "around or stored: use it only as `event.<name>` or bind it to a plain "
            "name, so that its listeners can be read"
        ]
    return []


def _event_star_import_findings(node: ast.AST) -> list[str]:
    """``from sqlalchemy.event import *``: the names it brings are not read."""
    if (
        isinstance(node, ast.ImportFrom)
        and node.level == 0
        and (node.module or "") in {_EVENT_PACKAGE, f"{_EVENT_PACKAGE}.api"}
        and any(alias.name == "*" for alias in node.names)
    ):
        return [
            f"Line {node.lineno}: star import from {node.module} hides the "
            "listeners a file registers"
        ]
    return []


def _cursor_event_string_findings(node: ast.AST, dict_keys: set[int]) -> list[str]:
    """A string that is, whole, the name of a cursor-level event: a listener is
    registered by that name however the call is spelled (``event.listen``, an
    aliased import, ``getattr(event, "listen")``, a name bound to the constant).
    A key of a dict display is no registration: a call that reads it as an event
    name is judged on its own (an unreadable name is reported)."""
    if id(node) in dict_keys or not isinstance(
        node, ast.Constant | ast.BinOp | ast.JoinedStr
    ):
        return []
    text = _const_str(node)
    if text not in _CURSOR_EVENTS:
        return []
    return [
        f'Line {node.lineno}: the string "{text}" names a cursor-level event: a '
        "listener on it runs around the cursor tenant check, or is handed the raw "
        "DBAPI cursor, and skips it"
    ]


def _cursor_attribute_findings(node: ast.Attribute) -> list[str]:
    """``<engine>.dispatch.before_cursor_execute`` (a listener list reached
    without ``event``) and an attribute that replaces or calls a dialect's
    ``do_execute`` family (``dialect.do_execute = fn``, ``setattr`` is a string)."""
    if node.attr not in _CURSOR_EVENTS:
        return []
    receiver = node.value
    if isinstance(receiver, ast.Attribute) and receiver.attr == "dispatch":
        receiver = receiver.value
    if isinstance(receiver, ast.Name) and receiver.id in {"self", "cls"}:
        return []  # the module's own object: ``self.do_execute``, ``self.dispatch.x``
    mentioned = {n.id for n in ast.walk(node.value) if isinstance(n, ast.Name)} | {
        n.attr for n in ast.walk(node.value) if isinstance(n, ast.Attribute)
    }
    if "dispatch" in mentioned:
        reason = "is the listener list of a cursor-level event, reached without `event`"
    elif node.attr in _DIALECT_CURSOR_METHODS and (
        "dialect" in mentioned or not isinstance(node.ctx, ast.Load)
    ):
        reason = "is the dialect method that holds the cursor tenant check"
    else:
        return []
    return [f"Line {node.lineno}: `.{node.attr}` {reason}"]


def _event_usage(
    tree: ast.AST,
) -> tuple[set[int], set[int], set[int], dict[int, ast.Call]]:
    """``(receivers, aliased, dict_keys, callees)`` of the nodes of ``tree``, by
    ``id``: what is the receiver of an attribute, the value of a plain
    assignment, a key of a dict display, and, by callee, the call it is of."""
    receivers: set[int] = set()
    aliased: set[int] = set()
    dict_keys: set[int] = set()
    callees: dict[int, ast.Call] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            receivers.add(id(node.value))
        elif isinstance(node, ast.Call):
            callees[id(node.func)] = node
        elif isinstance(node, ast.Dict):
            dict_keys.update(id(key) for key in node.keys if key is not None)
        aliased.update(id(value) for _name, value in _assignment_pairs(node))
    return receivers, aliased, dict_keys, callees


# TODO(owner, 2026-11-24): revisit — option B (accident-only) chosen over an allowlist of forms; review whether to tighten (tm: archcheck-revisit-allowed-forms)  # noqa: E501
def find_cursor_listeners(file_path: Path) -> list[str]:
    """A business module registering a listener at the cursor (SANDLOOM-C039).

    The cursor tenant check runs inside the dialect's ``do_execute`` family. A
    ``before_cursor_execute`` listener with ``retval=True`` rewrites the SQL text
    or the parameters after it read them, and a dialect listener that returns
    True makes SQLAlchemy skip the method that holds it; the cursor-level events
    hand the raw DBAPI cursor to the listener as well.

    The rule catches the mistakes of ordinary code, the ones a module author or an
    AI agent writes in good faith. A deliberate bypass (a registrar reached
    through a container, a computed event name, a dispatch internal) is not
    caught statically; row-level security, where enabled, is the boundary
    (ADR-0018 decision 8). No waiver comment admits a hit
    (``runner.NON_WAIVABLE_RULES``). It reports:

    - any string that is, whole, a cursor-level event name (``_CURSOR_EVENTS``):
      ``event.listen`` / ``@event.listens_for`` on an engine, a connection, the
      ``Engine`` class or a dialect, ``retval`` or not, under any alias of
      ``event`` or ``listen`` (``from sqlalchemy.event import listen as l``,
      ``from sqlalchemy.orm.events import event``, a name or a file imported from
      another file of the same tree that binds one, one hop:
      :func:`_sibling_event_bindings`), through ``getattr``, or a name bound to
      the constant; a dict key is not a registration;
    - ``listen`` / ``listens_for`` used other than as a direct call, called
      with an event name that is not a string literal, or called with an event
      that hands out the DBAPI connection or cursor (``_CONNECTION_EVENTS``)
      unless the target is an ORM session;
    - the ``sqlalchemy.event`` module passed around or stored in a field, a
      star import from it, a constant ``import_module`` of it;
    - ``<x>.dispatch.before_cursor_execute`` and an attribute that replaces or
      calls a dialect's ``do_execute`` family (not ``self.do_execute``).

    A listener on any other event stays allowed. Tests are not scanned.
    """
    tree = parse_file(file_path)
    bound = _event_bindings(tree, file_path)
    receivers, aliased, dict_keys, callees = _event_usage(tree)
    found: list[str] = []
    for node in ast.walk(tree):
        found.extend(_event_star_import_findings(node))
        if isinstance(node, ast.Name | ast.Attribute):
            found.extend(
                _event_reference_findings(node, bound, receivers, aliased, callees)
            )
        if isinstance(node, ast.Attribute):
            found.extend(_cursor_attribute_findings(node))
        found.extend(_cursor_event_string_findings(node, dict_keys))
    for line, module, _call in dynamic_imports(tree):
        if module == _EVENT_PACKAGE or module.startswith(f"{_EVENT_PACKAGE}."):
            found.append(
                f"Line {line}: imports {module} by name, which hides the listeners "
                "a file registers: import it with `from sqlalchemy import event`"
            )
    return list(dict.fromkeys(found))


def import_refs(tree: ast.AST, package: Sequence[str]) -> list[tuple[int, str, str]]:
    """``(line, absolute module, source text)`` of every import in ``tree``.

    ``from m import a, b`` yields ``m.a`` and ``m.b`` — the analyzer cannot
    tell a submodule from a symbol, and ``from sandloom import identity`` must
    resolve to ``sandloom_identity``, not to the bare namespace ``sandloom`` (a star
    import yields ``m``). Relative imports are resolved against ``package``;
    constant-string dynamic imports (:func:`dynamic_imports`) are included.
    """
    refs: list[tuple[int, str, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            refs.extend(
                (node.lineno, a.name, f"import {a.name}") for a in node.names if a.name
            )
        elif isinstance(node, ast.ImportFrom):
            base = (
                resolve_relative(list(package), node.level, node.module)
                if node.level
                else node.module
            )
            if not base:
                continue
            names = ", ".join(a.name for a in node.names)
            text = f"from {'.' * node.level}{node.module or ''} import {names}"
            for alias in node.names:
                target = base if alias.name == "*" else f"{base}.{alias.name}"
                refs.append((node.lineno, target, text))
    refs.extend(dynamic_imports(tree))
    return refs


def parse_imports(py_path: Path, *, source_root: Path) -> list[str]:
    """Absolute module names a file imports (see :func:`import_refs`)."""
    try:
        tree = parse_file(py_path)
    except Exception:  # noqa: BLE001 - unparsable file contributes no imports
        return []
    return [m for _l, m, _t in import_refs(tree, _package_of(py_path, source_root))]


# --------------------------------------------------------------------------- #
# ``sys.modules`` reads: an import that never says ``import``
# --------------------------------------------------------------------------- #

#: Methods that read, write or probe ONE key of ``sys.modules``.
_MODULES_KEY_METHODS = frozenset(
    {
        "get",
        "pop",
        "setdefault",
        "__getitem__",
        "__setitem__",
        "__delitem__",
        "__contains__",
    }
)
_KERNEL_PACKAGE = "sandloom"
_KERNEL_CORE = "sandloom.core"
#: The attributes of the ``sandloom`` package object a module may use: its public
#: subpackages. ``sandloom.core`` and every other name is the kernel.
_PUBLIC_PACKAGE_ATTRS = frozenset({"sdk", "shared"})


def _sys_modules_refusal(line: int, what: str) -> str:
    return (
        f"Line {line}: {what} (sys_modules: name the module with a constant string, "
        "or import it)"
    )


def _is_star_of_package(node: ast.ImportFrom) -> bool:
    """``from sandloom import *``."""
    return (
        node.level == 0
        and node.module == _KERNEL_PACKAGE
        and any(alias.name == "*" for alias in node.names)
    )


def _package_refusal(line: int, what: str) -> str:
    return (
        f"Line {line}: {what} (the sandloom package: only `sandloom.sdk` and "
        "`sandloom.shared` are public, import what you need from them)"
    )


class _SysModulesScan:
    """The reads of ``sys.modules`` in one file (see :func:`sys_modules_reads`).

    Names are resolved file-wide, not by scope, to a fixed point: a name that
    stands for ``sys``, ``sys.modules`` or ``vars(sys)`` anywhere stands for it
    everywhere (more is reported, never less). Every expression that IS one of the
    three is then judged by the way its parent uses it, and a use the scan cannot
    read is refused: an allow-list of what it understands, not a list of spellings.
    """

    def __init__(self, tree: ast.AST) -> None:
        self.tree = tree
        self.parents: dict[ast.AST, ast.AST] = {
            child: parent
            for parent in ast.walk(tree)
            for child in ast.iter_child_nodes(parent)
        }
        self.sys_names: set[str] = set()
        self.modules_names: set[str] = set()
        self.dict_names: set[str] = set()
        #: Names bound to the ``sandloom`` package object by ``import sandloom.x``
        #: and the attribute paths such imports name (``("core", "x")``).
        self.package_names: set[str] = set()
        self.import_paths: set[tuple[str, ...]] = set()
        self.builtins = {"builtins"}
        self.operators = {"operator"}
        self.callables: dict[str, set[str]] = {
            "getattr": {"getattr"},
            "vars": {"vars"},
            "attrgetter": set(),
        }
        self.dyn_modules, self.dyn_functions = _dynamic_import_callables(tree)
        self.consts = self._const_bindings()
        pairs = [pair for node in ast.walk(tree) for pair in _assignment_pairs(node)]
        #: Values assigned to a plain name: an alias, whose own uses are judged
        #: where they stand.
        self.alias_values = {id(value) for _name, value in pairs}
        self._bind_imports()
        self._bind_assignments(pairs)

    # -- bindings ----------------------------------------------------------- #

    def _const_bindings(self) -> dict[str, str]:
        """Names bound exactly once or more, always to the same constant string."""
        values: dict[str, list[str | None]] = {}
        bound: dict[str, int] = {}
        for node in ast.walk(self.tree):
            for name, value in _assignment_pairs(node):
                values.setdefault(name, []).append(_const_str(value))
            names: list[str] = []
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                names = [node.id]
            elif isinstance(node, ast.arg):
                names = [node.arg]
            elif isinstance(node, ast.Import | ast.ImportFrom):
                names = [(a.asname or a.name).split(".")[0] for a in node.names]
            elif (
                isinstance(
                    node,
                    ast.FunctionDef
                    | ast.AsyncFunctionDef
                    | ast.ClassDef
                    | ast.ExceptHandler,
                )
                and node.name
            ):
                names = [node.name]
            for name in names:
                bound[name] = bound.get(name, 0) + 1
        return {
            name: found[0]
            for name, found in values.items()
            if found[0] is not None
            and len(set(found)) == 1
            and bound.get(name, 0) == len(found)
        }

    def _bind_imports(self) -> None:
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    bound = alias.asname or alias.name.split(".")[0]
                    parts = alias.name.split(".")
                    if (
                        parts[0] == _KERNEL_PACKAGE
                        and len(parts) > 1
                        and not alias.asname
                    ):
                        # ``import sandloom.sdk`` binds the package, not ``sdk``
                        self.package_names.add(bound)
                        self.import_paths.add(tuple(parts[1:]))
                    if alias.name == "sys":
                        self.sys_names.add(bound)
                    elif alias.name == "builtins":
                        self.builtins.add(bound)
                    elif alias.name == "operator":
                        self.operators.add(bound)
            elif isinstance(node, ast.ImportFrom):
                source = None if node.level else node.module
                for alias in node.names:
                    self._bind_from_import(
                        source, alias.name, alias.asname or alias.name
                    )

    def _bind_from_import(self, source: str | None, name: str, bound: str) -> None:
        """``from <source> import <name> as <bound>``."""
        if name == "sys":  # ``from os import sys``
            self.sys_names.add(bound)
        elif source == "sys" and name in ("modules", "*"):
            self.modules_names.add("modules" if name == "*" else bound)
        elif source == "sys" and name == "__dict__":
            self.dict_names.add(bound)
        elif source == "builtins" and name in ("getattr", "vars"):
            self.callables[name].add(bound)
        elif source == "operator" and name == "attrgetter":
            self.callables["attrgetter"].add(bound)

    def _bind_assignments(self, pairs: list[tuple[str, ast.expr]]) -> None:
        changed = True
        while changed:
            changed = False
            for name, value in pairs:
                hits = [
                    (self.sys_names, self._is_sys(value)),
                    (self.modules_names, self._is_modules(value)),
                    (self.dict_names, self._is_dict(value)),
                    (self.package_names, self._is_package(value)),
                ]
                kind = self._callee_kind(value)
                if kind is not None:
                    hits.append((self.callables[kind], True))
                for names, hit in hits:
                    if hit and name not in names:
                        names.add(name)
                        changed = True

    def _callee_kind(self, func: ast.AST) -> str | None:
        """``getattr`` / ``vars`` / ``attrgetter`` for an expression naming one."""
        if isinstance(func, ast.Name):
            for kind, names in self.callables.items():
                if func.id in names:
                    return kind
        elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            if func.attr in ("getattr", "vars") and func.value.id in self.builtins:
                return func.attr
            if func.attr == "attrgetter" and func.value.id in self.operators:
                return "attrgetter"
        return None

    # -- what an expression is ---------------------------------------------- #

    def _is_sys(self, node: ast.AST) -> bool:
        """``sys`` under any name, ``os.sys``, ``__import__("sys")``,
        ``importlib.import_module("sys")``, ``sys.modules["sys"]``."""
        if isinstance(node, ast.NamedExpr):  # ``(s := sys).modules``
            return self._is_sys(node.value)
        if isinstance(node, ast.Name):
            return isinstance(node.ctx, ast.Load) and node.id in self.sys_names
        if isinstance(node, ast.Attribute):
            return node.attr == "sys"
        if isinstance(node, ast.Subscript):
            return self._is_modules(node.value) and _const_str(node.slice) == "sys"
        if isinstance(node, ast.Call):
            target = _dynamic_import_target(node, self.dyn_modules, self.dyn_functions)
            if target is not None:
                return target[1] == "sys"
            func = node.func
            return (
                isinstance(func, ast.Attribute)
                and func.attr in ("get", "__getitem__")
                and bool(node.args)
                and _const_str(node.args[0]) == "sys"
                and self._is_modules(func.value)
            )
        return False

    def _is_package(self, node: ast.AST) -> bool:
        """The ``sandloom`` package object: a name ``import sandloom.sdk`` bound
        (or an alias of one), and ``__import__("sandloom.sdk")``, which returns the
        top-level package unless it is given a ``fromlist``."""
        if isinstance(node, ast.NamedExpr):
            return self._is_package(node.value)
        if isinstance(node, ast.Name):
            return isinstance(node.ctx, ast.Load) and node.id in self.package_names
        if not isinstance(node, ast.Call) or len(node.args) > 3:
            return False
        func = node.func
        if not (
            (isinstance(func, ast.Name) and func.id == "__import__")
            or (isinstance(func, ast.Attribute) and func.attr == "__import__")
        ) or any(k.arg == "fromlist" for k in node.keywords):
            return False
        target = _dynamic_import_target(node, self.dyn_modules, self.dyn_functions)
        return target is not None and target[1].startswith(f"{_KERNEL_PACKAGE}.")

    def _is_dict(self, node: ast.AST) -> bool:
        """The namespace of ``sys``: ``vars(sys)``, ``sys.__dict__``,
        ``getattr(sys, "__dict__")``, or a name bound to one."""
        if isinstance(node, ast.NamedExpr):
            return self._is_dict(node.value)
        if isinstance(node, ast.Name):
            return isinstance(node.ctx, ast.Load) and node.id in self.dict_names
        if isinstance(node, ast.Attribute):
            return node.attr == "__dict__" and self._is_sys(node.value)
        if isinstance(node, ast.Call):
            kind = self._callee_kind(node.func)
            if kind == "vars":
                return len(node.args) == 1 and self._is_sys(node.args[0])
            return (
                kind == "getattr"
                and len(node.args) >= 2
                and self._is_sys(node.args[0])
                and _const_str(node.args[1]) == "__dict__"
            )
        return False

    def _is_modules(self, node: ast.AST) -> bool:
        """``sys.modules`` however reached: an attribute, ``getattr(sys,
        "modules")``, ``attrgetter("modules")(sys)``, ``vars(sys)["modules"]``,
        ``sys.__dict__.get("modules")``, or a name bound to one."""
        if isinstance(node, ast.NamedExpr):
            return self._is_modules(node.value)
        if isinstance(node, ast.Name):
            return isinstance(node.ctx, ast.Load) and node.id in self.modules_names
        if isinstance(node, ast.Attribute):
            return node.attr == "modules" and self._is_sys(node.value)
        if isinstance(node, ast.Subscript):
            return self._is_dict(node.value) and _const_str(node.slice) == "modules"
        if isinstance(node, ast.Call):
            func = node.func
            if self._callee_kind(func) == "getattr":
                return (
                    len(node.args) >= 2
                    and self._is_sys(node.args[0])
                    and _const_str(node.args[1]) == "modules"
                )
            if (
                isinstance(func, ast.Call)
                and self._callee_kind(func.func) == "attrgetter"
            ):
                return (
                    len(func.args) == 1
                    and _const_str(func.args[0]) == "modules"
                    and len(node.args) == 1
                    and self._is_sys(node.args[0])
                )
            if isinstance(func, ast.Attribute) and func.attr == "get":
                return (
                    self._is_dict(func.value)
                    and bool(node.args)
                    and _const_str(node.args[0]) == "modules"
                )
        return False

    # -- the text of a key -------------------------------------------------- #

    def _text(self, node: ast.AST) -> tuple[str, bool]:
        """``(known leading text, complete)`` of a key: a literal, a constant
        concatenation or f-string, a name bound to a constant string, and the
        text before the first hole of a ``%`` or ``.format`` template."""
        folded = _const_str(node)
        if folded is not None:
            return folded, True
        if isinstance(node, ast.Name):
            known = self.consts.get(node.id)
            return (known, True) if known is not None else ("", False)
        if isinstance(node, ast.JoinedStr):
            return self._fstring_text(node)
        if isinstance(node, ast.BinOp):
            return self._binop_text(node)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "format"
        ):
            return self._text(node.func.value)[0].split("{", 1)[0], False
        return "", False

    def _fstring_text(self, node: ast.JoinedStr) -> tuple[str, bool]:
        out = ""
        for part in node.values:
            if isinstance(part, ast.Constant) and isinstance(part.value, str):
                out += part.value
                continue
            if (
                isinstance(part, ast.FormattedValue)
                and part.conversion == -1
                and part.format_spec is None
            ):
                text, done = self._text(part.value)
                if done:
                    out += text
                    continue
            return out, False
        return out, True

    def _binop_text(self, node: ast.BinOp) -> tuple[str, bool]:
        if isinstance(node.op, ast.Add):
            left, done = self._text(node.left)
            if not done:
                return left, False
            right, done = self._text(node.right)
            return left + right, done
        if isinstance(node.op, ast.Mod):
            return self._text(node.left)[0].split("%", 1)[0], False
        return "", False

    # -- judging a use ------------------------------------------------------ #

    def run(self) -> tuple[list[tuple[int, str, str]], list[str]]:
        reads: list[tuple[int, str, str]] = []
        refused: list[str] = []
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom) and _is_star_of_package(node):
                refused.append(
                    _package_refusal(
                        node.lineno,
                        "a star import from sandloom brings in names the check "
                        "cannot read, the kernel package among them",
                    )
                )
            if not isinstance(node, ast.expr) or id(node) in self.alias_values:
                continue
            if self._is_sys(node):
                self._judge_sys(node, refused)
            if self._is_modules(node):
                self._judge_modules(node, reads, refused)
            if self._is_dict(node):
                self._judge_dict(node, refused)
            if self._is_package(node):
                self._judge_package(node, refused)
        return list(dict.fromkeys(reads)), list(dict.fromkeys(refused))

    def _judge_package(self, node: ast.expr, refused: list[str]) -> None:
        """A use of the ``sandloom`` package object: only ``.sdk`` and ``.shared``
        (or a path an ``import sandloom.a.b`` of this file names), by attribute or by
        a ``getattr`` with a constant name. Anything else is the kernel, or a use
        the scan cannot follow."""
        parent = self.parents.get(node)
        if isinstance(parent, ast.Expr):
            return  # ``__import__("sandloom.sdk")`` as a statement is an import
        attrs: list[str] = []
        cur: ast.AST = node
        while (
            isinstance(up := self.parents.get(cur), ast.Attribute) and up.value is cur
        ):
            attrs.append(up.attr)
            cur = up
        if attrs:
            if attrs[0] in _PUBLIC_PACKAGE_ATTRS or any(
                tuple(attrs[: len(path)]) == path for path in self.import_paths
            ):
                return
            refused.append(
                _package_refusal(node.lineno, f"`sandloom.{attrs[0]}` is the kernel")
            )
            return
        if isinstance(parent, ast.Call) and parent.args and parent.args[0] is node:
            if isinstance(parent.func, ast.Name) and parent.func.id == "hasattr":
                return
            if self._callee_kind(parent.func) == "getattr":
                name = _const_str(parent.args[1]) if len(parent.args) > 1 else None
                if name in _PUBLIC_PACKAGE_ATTRS:
                    return
                refused.append(
                    _package_refusal(
                        node.lineno,
                        "getattr reads an attribute of sandloom by a name that is "
                        "not `sdk` or `shared`, or that the check cannot read",
                    )
                )
                return
        refused.append(
            _package_refusal(
                node.lineno,
                "the sandloom package is handed to code the check cannot follow",
            )
        )

    def _attrgetter_names(self, call: ast.Call) -> list[str] | None:
        """The attribute paths of ``attrgetter(...)``, ``None`` when one is not a
        constant."""
        names = [_const_str(arg) for arg in call.args]
        return None if None in names or call.keywords else [n or "" for n in names]

    def _judge_sys(self, node: ast.expr, refused: list[str]) -> None:
        parent = self.parents.get(node)
        if isinstance(parent, ast.Attribute) and parent.value is node:
            # ``sys.argv``; ``.modules`` and ``.__dict__`` are judged as themselves.
            return
        if isinstance(parent, ast.Call) and parent.args and parent.args[0] is node:
            kind = self._callee_kind(parent.func)
            if kind == "vars":
                return
            if isinstance(parent.func, ast.Name) and parent.func.id == "hasattr":
                return
            if kind == "getattr":
                if len(parent.args) < 2 or _const_str(parent.args[1]) is not None:
                    return
                refused.append(
                    _sys_modules_refusal(
                        node.lineno,
                        "getattr reads an attribute of sys by a name it cannot read",
                    )
                )
                return
        if (
            isinstance(parent, ast.Call)
            and isinstance(parent.func, ast.Call)
            and self._callee_kind(parent.func.func) == "attrgetter"
            and any(arg is node for arg in parent.args)
        ):
            paths = self._attrgetter_names(parent.func)
            if paths is not None and all(
                p == "modules" or not {"modules", "__dict__"} & set(p.split("."))
                for p in paths
            ):
                return
            refused.append(
                _sys_modules_refusal(
                    node.lineno,
                    "attrgetter reads sys by a path the check cannot follow",
                )
            )
            return
        refused.append(
            _sys_modules_refusal(
                node.lineno, "the sys module is handed to code the check cannot follow"
            )
        )

    def _judge_modules(
        self, node: ast.expr, reads: list[tuple[int, str, str]], refused: list[str]
    ) -> None:
        parent = self.parents.get(node)
        line = node.lineno
        if isinstance(parent, ast.Subscript) and parent.value is node:
            self._judge_key(parent.slice, line, reads, refused)
            return
        if (
            isinstance(parent, ast.Compare)
            and len(parent.ops) == 1
            and isinstance(parent.ops[0], ast.In | ast.NotIn)
            and parent.comparators[0] is node
        ):
            self._judge_key(parent.left, line, reads, refused)
            return
        if isinstance(parent, ast.Attribute) and parent.value is node:
            call = self.parents.get(parent)
            if (
                parent.attr in _MODULES_KEY_METHODS
                and isinstance(call, ast.Call)
                and call.func is parent
            ):
                self._judge_key(
                    call.args[0] if call.args else None, line, reads, refused
                )
                return
            refused.append(
                _sys_modules_refusal(
                    line, f"sys.modules.{parent.attr} reads the whole of sys.modules"
                )
            )
            return
        refused.append(
            _sys_modules_refusal(
                line, "sys.modules is handed to code the check cannot follow"
            )
        )

    def _judge_dict(self, node: ast.expr, refused: list[str]) -> None:
        parent = self.parents.get(node)
        if (
            isinstance(parent, ast.Subscript)
            and parent.value is node
            and _const_str(parent.slice) is not None
        ):
            return  # ``vars(sys)["argv"]``; ``["modules"]`` is judged as sys.modules
        if isinstance(parent, ast.Attribute) and parent.value is node:
            call = self.parents.get(parent)
            if (
                parent.attr == "get"
                and isinstance(call, ast.Call)
                and call.func is parent
                and call.args
                and _const_str(call.args[0]) is not None
            ):
                return
        refused.append(
            _sys_modules_refusal(
                node.lineno,
                "the namespace of sys is read in a way the check cannot follow",
            )
        )

    def _judge_key(
        self,
        key: ast.AST | None,
        line: int,
        reads: list[tuple[int, str, str]],
        refused: list[str],
    ) -> None:
        if isinstance(key, ast.Name) and key.id == "__name__":
            return  # the module's own name: never the kernel
        text, complete = self._text(key) if key is not None else ("", False)
        if complete and text == _KERNEL_PACKAGE:
            refused.append(
                _sys_modules_refusal(
                    line,
                    "sys.modules['sandloom'] hands out the package, and its `core` "
                    "is the kernel",
                )
            )
        elif complete:
            reads.append((line, text, f"sys.modules[{text!r}]"))
        elif _KERNEL_CORE.startswith(text) or text.startswith(f"{_KERNEL_PACKAGE}."):
            # The key may name the kernel: only a prefix that rules it out passes.
            shown = f"starts with {text!r} and goes on" if text else "is"
            refused.append(
                _sys_modules_refusal(
                    line,
                    f"the key of sys.modules {shown} in a way the check cannot read",
                )
            )


def sys_modules_reads(tree: ast.AST) -> tuple[list[tuple[int, str, str]], list[str]]:
    """``(reads, refused)`` for the ``sys.modules`` reads of one file.

    A read whose key the scan can name (a literal, a constant fold, a name bound
    once to a constant string) is ``(line, module, text)``: an import in all but
    the keyword, judged by the same rules as ``import <module>``. A use it cannot
    follow comes back in ``refused`` as ``"Line N: ..."``: a key it cannot read or
    that may be the kernel, a bulk read (``.items()``, a loop, ``dict(sys.modules)``),
    ``sys.modules`` or ``sys`` handed to other code, ``sys.modules['sandloom']``.
    Covers ``sys`` under any name or alias, ``from sys import modules``,
    ``sys.__dict__`` / ``vars(sys)``, ``getattr(sys, "modules")``,
    ``operator.attrgetter("modules")(sys)``, ``__import__("sys")`` and
    ``importlib.import_module("sys")``; ``key in sys.modules`` and every
    single-key method (``get``, ``pop``, ``setdefault``, ``__getitem__`` ...).
    A key that is the module's own ``__name__`` is never the kernel and passes.

    The ``sandloom`` package object is judged the same way, since its ``core`` is
    the kernel: a name ``import sandloom.sdk`` binds (or an alias of it) and
    ``__import__("sandloom.sdk")`` (which returns the top-level package) may be used
    for ``.sdk`` and ``.shared`` only; ``sandloom.core.x``, a ``getattr`` of any other
    name and the package handed to other code come back in ``refused``, and so does
    ``from sandloom import *``.
    """
    return _SysModulesScan(tree).run()


#: The mixin that declares ``tenant_id`` AND opts a model into the tenant guard.
TENANT_SCOPED_MIXIN = "TenantScoped"


def _base_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript):  # Generic[...]-style bases
        return _base_name(node.value)
    return None


def _assigned_names(stmt: ast.stmt) -> list[str]:
    if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
        return [stmt.target.id]
    if isinstance(stmt, ast.Assign):
        return [t.id for t in stmt.targets if isinstance(t, ast.Name)]
    return []


def _class_assignment(cls: ast.ClassDef, name: str) -> ast.stmt | None:
    for stmt in cls.body:
        if name in _assigned_names(stmt):
            return stmt
    return None


def _call_name(call: ast.Call) -> str | None:
    return _base_name(call.func)


#: Column names that mark a table as holding per-tenant rows.
TENANT_LIKE_COLUMNS = ("tenant_id", "organization_id", "org_id", "workspace_id")


def collect_tenant_tables(files: Iterable[Path]) -> frozenset[str]:
    """Lower-cased ``__tablename__`` literals of ``TenantScoped`` models.

    Follows ``TenantScoped`` inheritance across files (for example a shared mixin
    in ``mixins.py`` inherited by a model in ``models.py``).
    """
    bases_by_name: dict[str, set[str]] = {}
    tables_by_name: dict[str, set[str]] = {}
    for file_path in files:
        try:
            tree = parse_file(file_path)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            cls_bases = [b for b in (_base_name(x) for x in node.bases) if b]
            bases_by_name.setdefault(node.name, set()).update(cls_bases)
            table_stmt = _class_assignment(node, "__tablename__")
            table_name = (
                _const_str(getattr(table_stmt, "value", None))
                if table_stmt is not None
                else None
            )
            if table_name:
                tables_by_name.setdefault(node.name, set()).add(table_name.lower())
    scoped_classes: set[str] = {TENANT_SCOPED_MIXIN}
    changed = True
    while changed:
        changed = False
        for name, base_set in bases_by_name.items():
            if name not in scoped_classes and base_set & scoped_classes:
                scoped_classes.add(name)
                changed = True
    return frozenset(
        table
        for cls_name in scoped_classes
        for table in tables_by_name.get(cls_name, ())
    )


def tenant_model_hits(file_path: Path) -> list[tuple[int, str, str | None]]:
    """``(line, name, table)`` of per-tenant tables outside ``TenantScoped``.

    See :func:`tenant_column_hits` (this drops the column name).
    """
    return [
        (line, name, table) for line, name, table, _ in tenant_column_hits(file_path)
    ]


def tenant_column_hits(  # noqa: C901
    file_path: Path,
) -> list[tuple[int, str, str | None, str]]:
    """``(line, name, table, column)`` of per-tenant tables outside ``TenantScoped``.

    An ORM model (a class assigning ``__tablename__`` / ``__table__``) that
    declares a tenant-like column (:data:`TENANT_LIKE_COLUMNS`: ``tenant_id``,
    ``organization_id``, ``org_id``, ``workspace_id``) — itself or through a
    mixin defined in the same file — but does not inherit ``TenantScoped``
    (directly or through a same-file base): the ORM tenant guard never filters
    it, so one forgotten ``where(organization_id == ...)`` leaks across
    tenants. Also every Core ``Table(name, metadata, Column("<tenant-like>",
    ...), ...)`` declaration (a per-tenant table the ORM guard cannot see at
    all). ``table`` is the literal table name, or ``None`` when it is not a
    string literal.
    """
    tree = parse_file(file_path)
    classes = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
    by_name = {c.name: c for c in classes}

    def bases(cls: ast.ClassDef) -> list[str]:
        return [b for b in (_base_name(x) for x in cls.bases) if b]

    def inherits(
        cls: ast.ClassDef,
        pred: Callable[[ast.ClassDef], bool],
        seen: frozenset[str],
    ) -> bool:
        if pred(cls):
            return True
        for base in bases(cls):
            local = by_name.get(base)
            if (
                local is not None
                and base not in seen
                and inherits(local, pred, seen | {base})
            ):
                return True
        return False

    def scoped(cls: ast.ClassDef) -> bool:
        return inherits(
            cls, lambda c: TENANT_SCOPED_MIXIN in bases(c), frozenset({cls.name})
        )

    def tenant_column(cls: ast.ClassDef) -> str | None:
        for column in TENANT_LIKE_COLUMNS:
            if inherits(
                cls,
                lambda c, col=column: _class_assignment(c, col) is not None,  # type: ignore[misc]
                frozenset({cls.name}),
            ):
                return column
        return None

    hits: list[tuple[int, str, str | None, str]] = []
    for cls in classes:
        table_stmt = _class_assignment(cls, "__tablename__") or _class_assignment(
            cls, "__table__"
        )
        if table_stmt is None or scoped(cls):
            continue
        column = tenant_column(cls)
        if column is None:
            continue
        value = getattr(table_stmt, "value", None)
        hits.append((cls.lineno, cls.name, _const_str(value), column))
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and _call_name(node) == "Table"):
            continue
        for arg in node.args[1:]:
            if (
                isinstance(arg, ast.Call)
                and _call_name(arg) in {"Column", "mapped_column"}
                and arg.args
                and _const_str(arg.args[0]) in TENANT_LIKE_COLUMNS
            ):
                table = _const_str(node.args[0]) if node.args else None
                column = _const_str(arg.args[0]) or "tenant_id"
                hits.append((node.lineno, f"Table({table!r})", table, column))
                break
    return sorted(hits)


__all__ = [
    "API_DIR_HINTS",
    "BEST_EFFORT_EFFECTS",
    "BEST_EFFORT_MARKER",
    "API_FILE_HINTS",
    "FORBIDDEN_BACKEND_ROOTS",
    "FORBIDDEN_FROM_CORE",
    "FORBIDDEN_FROM_DI",
    "FORBIDDEN_INFRA_MODULES",
    "FORBIDDEN_TEST_IMPORTS",
    "HTTP_METHODS",
    "RAW_PROVIDER_METHODS",
    "RAW_SQL_MARKER",
    "TENANT_LIKE_COLUMNS",
    "TENANT_SCOPED_MIXIN",
    "UOW_FORBIDDEN_METHODS",
    "collect_models_imports",
    "collect_tenant_tables",
    "dynamic_imports",
    "import_refs",
    "find_unportable_sql",
    "find_unsafe_tenant_sql",
    "find_yield_inside_unscoped",
    "find_engine_constructors",
    "find_cursor_listeners",
    "module_test_import_hits",
    "read_source",
    "endpoint_method",
    "find_contract_dto_leaks",
    "find_cross_module_imports",
    "find_endpoints_outside_api",
    "find_legacy_infra_imports",
    "find_kernel_handle_access",
    "find_kernel_handle_access_in_source",
    "find_kernel_internal_test_imports",
    "kernel_internal_test_imports",
    "find_orm_leakage",
    "find_raw_provider_calls",
    "find_schema_orm_imports",
    "find_unawaited_get_core",
    "find_unmarked_best_effort_effects",
    "find_uow_boundary_breaks",
    "has_any_endpoint",
    "is_api_file",
    "is_endpoint_decorator",
    "parse_file",
    "parse_imports",
    "resolve_relative",
    "scan_endpoint",
    "sql_function_hint",
    "sys_modules_reads",
    "tenant_column_hits",
    "tenant_model_hits",
]
