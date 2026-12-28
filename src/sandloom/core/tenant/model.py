"""Core TenantScoped mixin, explicit scoping helpers, guard caches, and shared state."""

from __future__ import annotations

import uuid
import weakref
from collections.abc import Mapping, Sequence
from contextlib import suppress
from contextvars import ContextVar
from typing import Any

from sqlalchemy import Column, PrimaryKeyConstraint, UniqueConstraint, Uuid, bindparam
from sqlalchemy import text as sa_text
from sqlalchemy.orm import (
    Mapped,
    Mapper,
    SessionTransaction,
    mapped_column,
    with_loader_criteria,
)
from sqlalchemy.sql.dml import Insert, ValuesBase
from sqlalchemy.sql.elements import ColumnClause, TextClause
from sqlalchemy.sql.schema import Table

from sandloom.core import error_codes
from sandloom.core.tenant_context import (
    MissingTenantError,
    UnsafeTenantOperationError,
    _current_tenant,
    current_tenant_id,
)


class TenantScoped:
    """Mixin marking a model as tenant-owned (adds the indexed ``tenant_id``).

    Inheriting this both declares the column and opts the model into automatic
    tenant filtering. Declare models as ``class Foo(TenantScoped, Base)``.
    """

    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False, index=True)

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)  # maps the class: __table__ exists
        table = cls.__dict__.get("__table__")
        if table is not None:
            _drop_redundant_tenant_index(table)
        # A new tenant-owned model changes the TenantScoped table set: drop the
        # guard's memoized table set and per-statement verdicts.
        _invalidate_guard_caches()


def _drop_redundant_tenant_index(table: Any) -> None:
    """Drop the mixin's plain ``tenant_id`` index when a unique key (primary
    key, unique constraint or unique index) of the table leads with
    ``tenant_id``: that key already serves every lookup the plain index would,
    so the index is pure write cost (and fails the redundant-index check,
    SANDLOOM-T012). Per-tenant natural keys stay tenant-first."""
    column = table.c.get("tenant_id")
    if column is None:
        return
    leading = [
        list(constraint.columns)[:1]
        for constraint in table.constraints
        if isinstance(constraint, (UniqueConstraint, PrimaryKeyConstraint))
    ] + [list(index.columns)[:1] for index in table.indexes if index.unique]
    if not any(first and first[0] is column for first in leading):
        return
    for index in list(table.indexes):
        if (
            not index.unique
            and list(index.columns) == [column]
            and getattr(index, "_column_flag", False)
        ):
            table.indexes.discard(index)
            column.index = None


def tenant_filter(model: Any) -> Any:
    """A ``model.tenant_id == <current tenant>`` clause (raises if unbound)."""
    return model.tenant_id == current_tenant_id()


def scoped(stmt: Any, model: Any) -> Any:
    """Add a fail-closed tenant filter to ``stmt`` for ``model``.

    ``scoped(select(Task), Task)`` is the explicit, hard-to-misuse read path:
    forgetting it is visible, and it raises rather than returning unscoped rows
    when no tenant is bound.
    """
    return stmt.where(tenant_filter(model))


def scoped_text(
    sql: str,
    *,
    param: str = "tenant_id",
    **params: Any,
) -> TextClause:
    """Build a raw SQL ``TextClause`` with the bound tenant already bound.

    Use this for reporting SQL (CTEs, window functions) over ``TenantScoped``
    tables instead of wrapping ``text()`` in ``unscoped()``.

    Fails closed:
    - raises :class:`MissingTenantError` if no tenant is bound;
    - raises :class:`UnsafeTenantOperationError` if ``sql`` does not reference
      ``:<param>`` or if ``params`` attempts to pass ``param``;
    - at execution, the tenant guard refuses execution parameters that override
      ``param`` and refuses reusing the statement under a different (or unbound)
      tenant.
    """
    tid = _plain_uuid(current_tenant_id())
    if param in params:
        raise UnsafeTenantOperationError(
            f"scoped_text() binds {param!r} from the current tenant context; "
            "do not pass it as a keyword argument"
        )
    clause = sa_text(sql)
    if param not in clause._bindparams:
        raise UnsafeTenantOperationError(
            f"scoped_text() requires the SQL text to reference :{param} so "
            "the bound tenant parameter is used in the query"
        )
    bound = clause.bindparams(bindparam(param, value=tid, type_=Uuid()), **params)
    _SCOPED_TEXT[bound] = param
    return bound


def _is_tenant_class(cls: Any) -> bool:
    return isinstance(cls, type) and issubclass(cls, TenantScoped)


# --------------------------------------------------------------------------- #
# Guard caches (hot path: every ORM execute with NO tenant bound)
# --------------------------------------------------------------------------- #
# An unbound ORM statement must be walked to prove it touches no TenantScoped
# table (~150us for a 3-table select with subqueries — comparable to a DB round
# trip). The verdict depends only on the statement's STRUCTURE and on the set of
# TenantScoped tables, so it is memoized per SQLAlchemy structural cache key
# (``_generate_cache_key().key`` — bind VALUES excluded; the key is memoized on
# the statement and reused by the compiled-SQL cache, so computing it here adds
# ~nothing). Both caches are dropped whenever a TenantScoped subclass is
# defined. The verdict cache is size-bounded (cleared wholesale on overflow).
_GUARD_CACHE_MAX = 2048


_tenant_tables_cache: frozenset[Any] | None = None


_tenant_names_cache: frozenset[str] | None = None


_reach_names_cache: frozenset[str] | None = None


_reference_cache: dict[Any, bool] = {}


_unsafe_core_cache: dict[Any, bool] = {}


#: Every constructed mapper of a TenantScoped class, imperatively mapped ones
#: included (a ``__table__`` attribute is declarative-only).
_tenant_mappers: weakref.WeakSet[Mapper[Any]] = weakref.WeakSet()


#: Counters (observability + the guard's micro-benchmark test).
guard_cache_stats: dict[str, int] = {"walks": 0, "hits": 0}


def _invalidate_guard_caches() -> None:
    global _tenant_tables_cache, _tenant_names_cache, _reach_names_cache
    _tenant_tables_cache = None
    _tenant_names_cache = None
    _reach_names_cache = None
    _reference_cache.clear()
    _unsafe_core_cache.clear()
    _mapper_sql_cache.clear()
    _mapper_names_cache.clear()


def _tenant_tables() -> frozenset[Any]:
    """Tables of every mapped TenantScoped model: ``mapper.tables`` of each
    TenantScoped mapper, so a joined or imperatively mapped model counts too."""
    global _tenant_tables_cache
    cached = _tenant_tables_cache
    if cached is not None:
        return cached
    result = frozenset(
        table for mapper in tuple(_tenant_mappers) for table in mapper.tables
    )
    _tenant_tables_cache = result
    return result


def _tenant_names() -> frozenset[str]:
    """The lower-cased NAMES of the tenant tables.

    The guard never trusts a ``Table`` object's identity: a lightweight
    ``table("x")``, a second ``Table("x", MetaData())`` and ``to_metadata`` all
    name the same physical table. The schema is not part of the match (a
    ``schema_translate_map`` rewrites it at render time): a same-named table of
    another schema is refused too, the safe direction.
    """
    global _tenant_names_cache
    cached = _tenant_names_cache
    if cached is not None:
        return cached
    result = frozenset(str(table.name).lower() for table in _tenant_tables())
    _tenant_names_cache = result
    return result


#: Stands in a fragment's identifiers for a name no scan can read (a PostgreSQL
#: ``U&"..."`` identifier spells its characters as escapes).
_UNREADABLE = 'u&"'


def _reach_names() -> frozenset[str]:
    """What reaching a tenant table means at the cursor: the tenant table names
    and the :data:`_UNREADABLE` marker; empty while no TenantScoped model is
    mapped (nothing to guard: the cursor rule costs one set check)."""
    global _reach_names_cache
    cached = _reach_names_cache
    if cached is not None:
        return cached
    names = _tenant_names()
    result = names | {_UNREADABLE} if names else names
    _reach_names_cache = result
    return result


#: What the ``do_orm_execute`` guard decided on, by STATEMENT: a private weak map
#: from the statement object the guard checked to the kind of approval. At the
#: cursor a statement that reaches a tenant table is admitted only when
#: ``context.invoked_statement`` is in it (or as a flush write, below). Nothing
#: is written to the statement or its execution options, so no execution
#: inherits, reads or replays an approval it was not given: a statement a later
#: listener swapped in, a follow-up loader execution, a copy of the options.
_APPROVED: weakref.WeakKeyDictionary[Any, int] = weakref.WeakKeyDictionary()


#: Approval kinds. ``_CRITERION``: the guard attached its tenant criterion, so
#: the statement must carry the criterion's bound tenant at the cursor.
#: ``_TRUSTED``: a column load of a stamped instance, or the caller's own
#: ``text()`` (their responsibility: ``scoped()`` / the ``unsafe-tenant-sql``
#: check / RLS).
_CRITERION = 1


_TRUSTED = 2


_SCOPED_TEXT_APPROVAL = 3


#: ``scoped_text()`` clauses mapped to their bound tenant parameter name.
_SCOPED_TEXT: weakref.WeakKeyDictionary[TextClause, str] = weakref.WeakKeyDictionary()


#: ``InstanceState.info`` key: the ``tenant_id`` the row carried when the
#: instance was READ from the database, or when a flush that inserted it
#: succeeded. A forged, merged-without-load or unpickled instance carries none;
#: an insert loses it when its transaction ends without committing.
_STAMP = "sandloom.tenant_id"


#: Per session TRANSACTION (the root or a savepoint, whichever was innermost when
#: the flush ran): the instances it inserted and stamped, with the tenant of the
#: stamp, that no commit has made permanent yet. Releasing a savepoint moves its
#: records to the parent; a root commit drops them (the rows exist); a
#: transaction that ENDS still holding records ended without committing (a
#: rollback, a ``close()`` with a savepoint open, an exception), so the stamps go.
_pending_inserts: weakref.WeakKeyDictionary[
    SessionTransaction, dict[Any, uuid.UUID]
] = weakref.WeakKeyDictionary()


class _FlushWindow:
    """What ONE ``Session._flush`` may write at the cursor: the rows the mapper
    events verified during it, and nothing else.

    * ``tables``: the ``Table`` OBJECTS of the mappers whose INSERT was verified
      (a statement over another ``Table`` object of the same name is none of them);
    * ``rows``: ``(Table, primary key)`` of every row a verified UPDATE or DELETE
      may write: the table object, and the key the events read in that table's
      own primary-key order (never a parameter);
    * ``inserted``: the instances the flush inserts, with the tenant verified
      for each. They are stamped when the flush succeeds, never before.
    """

    __slots__ = ("inserted", "rows", "tables")

    def __init__(self) -> None:
        self.tables: set[Table] = set()
        self.rows: set[tuple[Table, tuple[Any, ...]]] = set()
        self.inserted: dict[Any, uuid.UUID] = {}


#: The running flush (``None``: no flush is running).
_flush_window: ContextVar[_FlushWindow | None] = ContextVar(
    "sandloom_flush_window", default=None
)


def _approve(statement: Any, kind: int) -> None:
    # a statement that cannot be weakly referenced is never approved: the cursor
    # refuses it (every SQLAlchemy statement can be referenced)
    with suppress(TypeError):
        _APPROVED[statement] = kind


def _approval_of(statement: Any) -> int | None:
    try:
        return _APPROVED.get(statement)
    except TypeError:  # ``None`` or a statement that cannot be referenced
        return None


def _params_of(context: Any) -> list[dict[str, Any]]:
    return context.compiled_parameters or []


def _plain_uuid(value: uuid.UUID) -> uuid.UUID:
    """``value`` as a plain ``uuid.UUID``: a database driver returns its own
    subclass of it (asyncpg: ``asyncpg.pgproto.pgproto.UUID``), which carries the
    same 128 bits and nothing the guard would have to trust."""
    return value if type(value) is uuid.UUID else uuid.UUID(int=value.int)


def _bound_tenant() -> uuid.UUID | None:
    """The tenant bound now, as a plain ``uuid.UUID`` (``bind_tenant`` stores
    what it is given, and a tenant read from the database is a driver subclass)."""
    tid = _current_tenant.get()
    if tid is None or type(tid) is uuid.UUID:  # the common case: no second call
        return tid
    return _plain_uuid(tid)


def _is_bound_tenant(value: object, tid: uuid.UUID) -> bool:
    """``value`` is the bound tenant: a plain ``uuid.UUID`` equal to ``tid``.

    Every tenant comparison of the guard on a value a caller can supply goes
    through here, never ``value == tid``: ``==`` runs the ``__eq__`` of the object
    the caller supplied, and a ``uuid.UUID`` subclass whose ``__eq__`` says yes is
    bound to the database as the UUID it was built from, whatever it claimed to
    equal. The exact type rules every such object out; the flush-path handlers
    first replace an honest subclass (a driver's) by the plain bound tenant
    (:func:`_adopt_bound_tenant`), so only a subclass that does not read as the
    bound tenant everywhere reaches the refusal."""
    return type(value) is uuid.UUID and value == tid


def _adopt_bound_tenant(instance: Any, tid: uuid.UUID) -> bool:
    """``instance.tenant_id`` is the bound tenant, as the plain value the flush
    binds. A ``uuid.UUID`` subclass whose value, equality and bytes all say it is
    ``tid`` (a UUID the driver read, a bound tenant copied from a loaded row) is
    replaced by ``tid`` itself, so nothing of the caller's object is ever bound
    to a statement; one that disagrees with itself (``__eq__`` says yes, its bits
    say another tenant) or with the bound tenant is refused."""
    value = instance.tenant_id
    if type(value) is uuid.UUID:  # the common case: the exact check of _is_bound_tenant
        return bool(value == tid)
    if (
        isinstance(value, uuid.UUID)
        and value == tid
        and value.int == tid.int
        and value.bytes == tid.bytes
    ):
        instance.tenant_id = tid
        return True
    return False


def _value_keys(values: Any) -> set[str]:
    """The column names a ``.values()`` mapping sets (a key is a name or a column)."""
    return {
        key.key if isinstance(key, ColumnClause) else key
        for key in values
        if isinstance(key, (str, ColumnClause))
    }


#: The column that carries a row's tenant (``TenantScoped.tenant_id``).
_TENANT_COLUMN = "tenant_id"


def _tenant_column(table: Table) -> Column[Any] | None:
    """The ``tenant_id`` column of ``table``, found by NAME: a column's key (the
    name of its parameter) is no proof of which column it is."""
    return next((column for column in table.c if column.name == _TENANT_COLUMN), None)


def _supplied_keys(statement: ValuesBase) -> list[Any] | None:
    """The keys the statement's own ``.values()`` / ``.ordered_values()`` assign
    (``ordered_values()`` keeps its pairs in ``_values`` since SQLAlchemy 2.1);
    ``None`` when a row is positional (it assigns every column of the table by
    position). An ``INSERT ... SELECT`` never gets here: it is not
    ``persistence_shaped``."""
    keys: list[Any] = list(statement._values or ())
    for batch in statement._multi_values:
        for row in batch:
            if not isinstance(row, Mapping):
                return None
            keys.extend(row)
    return keys


def _supplies_tenant_id(statement: ValuesBase) -> bool:
    """The statement's own values name (or may name) the ``tenant_id`` column,
    resolved by column NAME, not by the key a value is passed under. The
    persistence layer never does: it passes a column's value as an execution
    parameter, and ``tenant_id`` only ever as the bound tenant. A caller-built
    statement that sets the column itself (a literal, an expression, a key that
    spells another column's name) is refused whatever its parameters say.
    Fails closed for a key it cannot resolve and for a positional row."""
    keys = _supplied_keys(statement)
    if keys is None:
        return True
    table = statement.table
    for key in keys:
        if isinstance(key, ColumnClause):
            name = str(key.name)
        elif isinstance(key, str):
            column = table.c.get(key)
            name = key if column is None else str(column.name)
        else:
            return True
        if name == _TENANT_COLUMN:
            return True
    return False


def _columns_set_by_every_row(statement: ValuesBase) -> set[str]:
    """The columns EVERY row of ``statement.values(...)`` sets itself: their
    SQL-expression defaults are never rendered (``ordered_values()`` pairs live in
    ``_values``). An ``INSERT ... SELECT`` sets the columns of its target list.
    Nothing is known when the values arrive with the execution (``insert(Model)``
    with a parameter list) or as positional rows, so the set is empty then and
    every default counts."""
    if isinstance(statement, Insert) and statement.select is not None:
        return _value_keys(statement._select_names or ())
    rows: list[Mapping[Any, Any] | Sequence[Any]] = []
    if statement._values:
        rows.append(statement._values)
    rows.extend(row for batch in statement._multi_values for row in batch)
    if not rows or not all(isinstance(row, Mapping) for row in rows):
        return set()
    return set.intersection(*(_value_keys(row) for row in rows))


_mapper_sql_cache: weakref.WeakKeyDictionary[Mapper[Any], bool] = (
    weakref.WeakKeyDictionary()
)


_mapper_names_cache: weakref.WeakKeyDictionary[Mapper[Any], frozenset[str]] = (
    weakref.WeakKeyDictionary()
)


_mapper_layout_cache: weakref.WeakKeyDictionary[
    Mapper[Any], tuple[tuple[Table, tuple[int, ...]], ...]
] = weakref.WeakKeyDictionary()


def _model_names(mappers: list[Any]) -> str:
    names = sorted({m.class_.__name__ for m in mappers})
    return ", ".join(names) or "a TenantScoped table reached through a join"


def _statement_kind(state: Any) -> str:
    for kind in ("select", "update", "delete", "insert"):
        if getattr(state, f"is_{kind}", False):
            return kind.upper()
    return "statement"


def _missing_tenant(operation: str, models: str) -> MissingTenantError:
    """The fail-closed refusal, naming the model (SANDLOOM-R001)."""
    return MissingTenantError(
        f"{operation} on TenantScoped model {models} ran with no tenant bound. "
        + error_codes.fix_line("SANDLOOM-R001")
    )


#: Bound-parameter name of the tenant VALUE in the guard's criterion.
TENANT_CRITERIA_PARAM = "sandloom_tenant_id__"


def _tenant_criteria_value() -> uuid.UUID:
    """The tenant bound NOW — called by SQLAlchemy when it builds the
    statement's parameters for an execution (never cached in the statement or
    the compiled cache). Fails closed if the context lost its tenant."""
    tid = _bound_tenant()
    if tid is None:
        raise MissingTenantError(
            "tenant-scoped ORM operation has no bound tenant at execution time"
        )
    return tid


def _build_tenant_criteria() -> Any:
    """The guard's loader criterion, built ONCE: only its STRUCTURE is shared.

    ``tenant_id = :sandloom_tenant_id__`` where the parameter's value is a callable
    reading the current tenant context at execution time. Building
    ``with_loader_criteria`` per statement (lambda analysis, coercion, a fresh
    closure value) cost ~2/3 of the tenant layer on the S5 ladder.
    """
    tenant = bindparam(
        TENANT_CRITERIA_PARAM,
        callable_=_tenant_criteria_value,
        type_=Uuid(),
    )
    return with_loader_criteria(
        TenantScoped,
        lambda cls: cls.tenant_id == tenant,
        include_aliases=True,
    )


_tenant_criteria: Any = None
