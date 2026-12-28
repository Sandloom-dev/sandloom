"""Tenant SQL, unscoped-session, and tenant-table/column analyzers."""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from pathlib import Path

from sandloom.core.archcheck.analyzers._ast import _const_str, parse_file
from sandloom.core.archcheck.analyzers._scopes import (
    _bound_names_of,
    _names_by_scope,
    _parameter_names,
)

_SQL_BARE_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")

_SQL_QUOTED_IDENTIFIER = re.compile(r'"((?:[^"]|"")*)"|`((?:[^`]|``)*)`|\[([^\]]*)\]')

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
