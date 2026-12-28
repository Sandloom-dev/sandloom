"""Infrastructure, raw provider, kernel-handle, and engine-constructor analyzers."""

from __future__ import annotations

import ast
from pathlib import Path

from sandloom.core.archcheck.analyzers._ast import (
    _assignment_pairs,
    _reflective_attr_names,
    dynamic_imports,
    parse_file,
)
from sandloom.core.archcheck.analyzers._scopes import (
    _ENGINE_VALUE_TYPES,
    _chain,
    _names_by_scope,
    _rooted_in_sqlalchemy,
    _sqlalchemy_bound_names,
    _sqlalchemy_dynamic_imports,
)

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
