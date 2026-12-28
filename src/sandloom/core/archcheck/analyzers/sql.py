"""SQL dialect, datetime, portability, and cursor-listener analyzers."""

from __future__ import annotations

import ast
import functools
import re
from collections.abc import Iterable, Iterator
from pathlib import Path

from sandloom.core.archcheck.analyzers import _ast
from sandloom.core.archcheck.analyzers._ast import (
    _all_lines,
    _assignment_pairs,
    _callee,
    _const_str,
    _has_marker,
    _is_true,
    _keyword_names,
    _parsed,
    _root_name_and_attrs,
    dynamic_imports,
    parse_file,
)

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
        for name, paths in _event_bindings(_ast.parse_file(Path(path))).items()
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
