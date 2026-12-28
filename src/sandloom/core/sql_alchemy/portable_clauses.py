"""Database-portable index, prefix, DML, lock, and transaction clause helpers.

Part of :mod:`sandloom.core.sql_alchemy.portable`; business modules import
the public forms from :mod:`sandloom.sdk.data`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from types import MappingProxyType
from typing import Any, cast

from sqlalchemy import (
    ColumnElement,
    Index,
    Select,
    TextClause,
    text,
)
from sqlalchemy.engine import Dialect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.compiler import SQLCompiler
from sqlalchemy.sql.elements import ColumnClause

from sandloom.core.sql_alchemy.portable_dialect import (
    INDEX_FORM,
    PARTIAL_WHERE,
    PREFIX_COLUMNS,
    ArrayInsert,
    ConflictInsert,
    LockKey,
    LockScope,
    LockStatement,
    RowSecurity,
    UnsupportedSqlForm,
    _registered,
    _require,
    _state,
    _track,
    check_lock_key,
    check_unit_shape,
    dialect_name,
    dialect_of_url,
    renderer_features,
    sql_dialect,
)


def is_partial_index(index: Index) -> bool:
    """Whether ``index`` covers only the rows a condition selects
    (:func:`partial_index`), read from the form, not from a database's options."""
    return PARTIAL_WHERE in index.info


def is_plain_index(index: Index) -> bool:
    """Whether ``index`` is an ordinary ordered index over every row: not
    partial and not made by a form whose renderer chooses another access
    method (:func:`search_index`, :func:`fulltext_index`). The planner's
    unique-key and covering-index decisions read this on every database."""
    return PARTIAL_WHERE not in index.info and INDEX_FORM not in index.info


def _like_prefix(prefix: str) -> str:
    escaped = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return escaped + "%"


def prefix_pattern(dialect: str, prefix: str, *, ignore_case: bool) -> str:
    """The value to bind for a literal ``prefix`` filter on ``dialect``,
    read by :func:`prefix_match`."""
    member = getattr(sql_dialect(dialect), "prefix_pattern", None)
    if callable(member):
        return str(member(prefix, ignore_case=ignore_case))
    return _like_prefix(prefix)


def prefix_match(
    dialect: str, column: Any, pattern: Any, *, ignore_case: bool
) -> ColumnElement[bool]:
    """``column`` starts with the prefix bound as ``pattern``
    (:func:`prefix_pattern`); case-sensitive unless ``ignore_case``."""
    member = getattr(sql_dialect(dialect), "prefix_match", None)
    if callable(member):
        return cast(
            "ColumnElement[bool]", member(column, pattern, ignore_case=ignore_case)
        )
    if ignore_case:
        return cast("ColumnElement[bool]", column.ilike(pattern, escape="\\"))
    return cast("ColumnElement[bool]", column.like(pattern, escape="\\"))


def _condition(where: str | ColumnElement[bool] | TextClause) -> Any:
    return text(where) if isinstance(where, str) else where


def partial_index(
    name: str,
    *columns: str | ColumnElement[Any],
    where: str | ColumnElement[bool] | TextClause,
    unique: bool = False,
) -> Index:
    """An index over the rows ``where`` selects, for ``__table_args__``.

    ``unique=True`` makes the columns unique among those rows only, such as
    one pending invitation per email::

        partial_index("uq_inv", "email", where="accepted_at IS NULL", unique=True)

    Each database's renderer writes the condition its own way. A database
    whose renderer cannot is refused at startup and by the migration
    environment rather than given an index over every row.
    """
    index = Index(name, *columns, unique=unique)
    index.info[PARTIAL_WHERE] = _condition(where)
    return _track(index)


class _SearchOperand(ColumnClause[Any]):
    """One column of a :func:`search_index`, written by the database's renderer."""

    # DDL only: never part of a cached statement.
    inherit_cache = False

    def __init__(self, column: str, case_insensitive: bool) -> None:
        super().__init__(column)
        self.case_insensitive = case_insensitive


@compiles(_SearchOperand)
def _compile_search_operand(
    element: _SearchOperand, compiler: SQLCompiler, **_kw: Any
) -> str:
    dialect = compiler.dialect.name
    sql = _require(dialect, "search_index").search_operand(
        element.name, element.case_insensitive
    )
    if sql is None:
        raise UnsupportedSqlForm("search_index", dialect)
    return sql


def _creates_prefix_index(*_args: Any, dialect: Dialect, **_kw: Any) -> bool:
    renderer = sql_dialect(dialect.name)
    member = getattr(renderer, "prefix_index_options", None)
    return member is not None and member(()) is not None


def prefix_index(name: str, *columns: str) -> Index:
    """An index serving left-anchored ``LIKE 'prefix%'`` scans.

    Created only on databases whose renderer declares ``prefix_index_options``
    (PostgreSQL: ``varchar_pattern_ops`` so prefix scans use the index on
    non-C locales); skipped elsewhere (SQLite skips it via ``ddl_if``).
    """
    index = Index(name, *columns).ddl_if(callable_=_creates_prefix_index)
    index.info[INDEX_FORM] = "prefix_index"
    index.info[PREFIX_COLUMNS] = tuple(columns)
    return _track(index)


def _creates_search_index(*_args: Any, dialect: Dialect, **_kw: Any) -> bool:
    renderer = sql_dialect(dialect.name)
    return renderer is not None and renderer.search_index_options() is not None


def search_index(
    name: str,
    *columns: str,
    case_insensitive: Iterable[str] = (),
) -> Index:
    """An index that serves substring search (``column.ilike('%term%')``).

    Name each :class:`CaseInsensitiveText` column in ``case_insensitive``; a
    search on it compares ``cast(column, Text)`` to use the index. The index
    is created only on a database whose renderer has one (PostgreSQL: a
    ``pg_trgm`` GIN index, the extension the generated deploy files create);
    elsewhere the search runs unindexed.
    """
    folded = frozenset(case_insensitive)
    unknown = folded.difference(columns)
    if unknown:
        raise ValueError(
            f"search_index {name!r}: case_insensitive names columns it does "
            f"not index: {sorted(unknown)}"
        )
    operands = [_SearchOperand(column, column in folded) for column in columns]
    index = Index(name, *operands).ddl_if(callable_=_creates_search_index)
    index.info[INDEX_FORM] = "search_index"
    return _track(index)


def conflict_insert(table: Any, *, session: AsyncSession) -> ConflictInsert:
    """``INSERT`` with ``.on_conflict_do_nothing()`` / ``.on_conflict_do_update()``.

    Takes a model class or a table and the session the statement runs on, and
    returns the insert of that session's database, with ``.values()``,
    ``.returning()`` and ``.excluded``. A database without ``ON CONFLICT``
    refuses with :class:`UnsupportedSqlForm`.
    """
    return conflict_insert_for(session, table)


def conflict_insert_for(bind: Any, table: Any) -> ConflictInsert:
    """:func:`conflict_insert` where only a dialect, a dialect name or a
    connection is at hand (``bind``, read by :func:`dialect_name`)."""
    dialect = dialect_name(bind)
    renderer = _registered.get(dialect) if _state["loaded"] else sql_dialect(dialect)
    if renderer is None:
        raise UnsupportedSqlForm("conflict_insert", dialect, renderer=False)
    statement = renderer.conflict_insert(table)
    if statement is None:
        raise UnsupportedSqlForm("conflict_insert", dialect)
    return statement


def greatest_for(bind: Any, *exprs: Any) -> ColumnElement[Any]:
    """The largest of ``exprs`` on the database of ``bind`` (see
    :func:`dialect_name`); ``NULL`` arguments follow the database's rule."""
    dialect = dialect_name(bind)
    element = _require(dialect, "greatest").greatest(*exprs)
    if element is None:
        raise UnsupportedSqlForm("greatest", dialect)
    return element


def greatest(*exprs: Any, session: AsyncSession) -> ColumnElement[Any]:
    """The largest of ``exprs``, written for ``session``'s database::

        set_={"seen": greatest(Item.seen, stmt.excluded.seen, session=s)}

    Give it non-``NULL`` arguments (``coalesce`` them): databases disagree on
    what the largest of a ``NULL`` is.
    """
    return greatest_for(session, *exprs)


def id_in_for(
    bind: Any, column: Any, ids: Sequence[Any], *, key: str = "ids"
) -> ColumnElement[bool]:
    """``column`` is one of ``ids`` on the database of ``bind``, bound as
    the parameter ``key`` (a prebuilt statement takes ``{key: [...]}`` at
    execution). PostgreSQL binds one array (``= ANY(:key)``), so the
    statement is the same for any number of ids."""
    dialect = dialect_name(bind)
    element = _require(dialect, "id_in").id_in(column, ids, key=key)
    if element is None:
        raise UnsupportedSqlForm("id_in", dialect)
    return element


def array_insert_sql_for(bind: Any, inserts: Sequence[ArrayInsert]) -> str | None:
    """The renderer's :meth:`SqlDialect.array_insert_sql` for the database
    of ``bind``; ``None`` without one (the caller writes row by row)."""
    renderer = sql_dialect(dialect_name(bind))
    return None if renderer is None else renderer.array_insert_sql(inserts)


def optional_lock_statement_for(
    bind: Any, key: LockKey, *, scope: LockScope, wait: bool
) -> LockStatement | None:
    """The renderer's :meth:`SqlDialect.lock_statement` for the database of
    ``bind`` (see :func:`dialect_name`: a sync connection or an async
    session alike); ``None`` without a renderer or without such a lock, for
    a caller that has a correct answer unlocked. Run it as
    ``execute(lock.statement, lock.parameters)``."""
    dialect = dialect_name(bind)
    renderer = _registered.get(dialect) if _state["loaded"] else sql_dialect(dialect)
    if renderer is None:
        check_lock_key(key)
        return None
    return renderer.lock_statement(key, scope=scope, wait=wait)


def lock_statement_for(
    bind: Any, key: LockKey, *, scope: LockScope, wait: bool
) -> LockStatement:
    """:func:`optional_lock_statement_for` that refuses a database without
    such a lock (:class:`UnsupportedSqlForm`, SANDLOOM-R015) rather than run
    the section unlocked. The caller executes it; ``wait=False`` selects
    whether it locked."""
    dialect = dialect_name(bind)
    statement = _require(dialect, "lock_statement").lock_statement(
        key, scope=scope, wait=wait
    )
    if statement is None:
        raise UnsupportedSqlForm(f"lock_statement(scope={scope!r})", dialect)
    return statement


def unlock_statement_for(bind: Any, key: LockKey) -> LockStatement:
    """The statement that releases the session lock ``key`` taken with
    :func:`lock_statement_for` on the same connection."""
    dialect = dialect_name(bind)
    statement = _require(dialect, "unlock_statement").unlock_statement(key)
    if statement is None:
        raise UnsupportedSqlForm("unlock_statement", dialect)
    return statement


def for_update_for(
    bind: Any, stmt: Select[Any], *, skip_locked: bool, read: bool = False
) -> Select[Any]:
    """The renderer's :meth:`SqlDialect.for_update` of ``stmt`` for the
    database of ``bind``; refuses a database without a renderer."""
    dialect = dialect_name(bind)
    renderer = _registered.get(dialect) if _state["loaded"] else sql_dialect(dialect)
    if renderer is None:
        raise UnsupportedSqlForm("for_update", dialect, renderer=False)
    return renderer.for_update(stmt, skip_locked=skip_locked, read=read)


def row_security_for(bind: Any) -> RowSecurity | None:
    """The renderer's :meth:`SqlDialect.row_security` for the database of
    ``bind`` (see :func:`dialect_name`); ``None`` without a renderer or
    without row security. Ask once per engine, not per statement."""
    renderer = sql_dialect(dialect_name(bind))
    return None if renderer is None else renderer.row_security()


def row_security_of_url(url: str) -> RowSecurity | None:
    """:func:`row_security_for` the database a URL names (build-free)."""
    return row_security_for(dialect_of_url(url))


_NO_OPTIONS: Mapping[str, Any] = MappingProxyType({})


def begin_statement_for(
    bind: Any, *, write: bool, read_only: bool, snapshot: bool
) -> str | None:
    """The renderer's :meth:`SqlDialect.begin_statement` for the database of
    ``bind``; ``None`` (the plain ``BEGIN``) without a renderer. Ask once per
    engine and combination, not per unit."""
    check_unit_shape(write=write, read_only=read_only)
    renderer = sql_dialect(dialect_name(bind))
    if renderer is None:
        return None
    return renderer.begin_statement(write=write, read_only=read_only, snapshot=snapshot)


def transaction_options_for(
    bind: Any, *, read_only: bool, snapshot: bool | None
) -> Mapping[str, Any]:
    """The renderer's :meth:`SqlDialect.transaction_options` for the database
    of ``bind``, read-only; empty without a renderer. Ask once per engine and
    combination, not per unit."""
    renderer = sql_dialect(dialect_name(bind))
    if renderer is None:
        return _NO_OPTIONS
    return MappingProxyType(
        dict(renderer.transaction_options(read_only=read_only, snapshot=snapshot))
    )


def relaxed_commit_clause_for(bind: Any) -> ColumnElement[bool] | None:
    """The renderer's :meth:`SqlDialect.relaxed_commit_clause` for the
    database of ``bind``; ``None`` without a renderer or without one."""
    renderer = sql_dialect(dialect_name(bind))
    return None if renderer is None else renderer.relaxed_commit_clause()


#: Connection ``info`` key the driver sets while the running transaction
#: holds the database's only write lock (a database whose writers are serial:
#: SQLite's ``BEGIN IMMEDIATE``), and clears when it ends. There every
#: transaction lock is already held, so a renderer answers
#: :meth:`SqlDialect.lock_statement` with ``None`` and the kernel's
#: transaction locks succeed only inside such a transaction.
WRITE_LOCK_HELD = "sandloom.write_lock_held"
#: Connection ``info`` key beside :data:`WRITE_LOCK_HELD`: a weak reference to
#: the asyncio task whose transaction took the lock (a driver of a database
#: whose writers are serial sets it; kernel use: nested units).
WRITE_LOCK_TASK = "sandloom.write_lock_task"
#: Connection ``info`` key: a transaction that has not taken the write lock
#: yet but may (one begun at its first write): a sync callable of the
#: connection that takes it now (kernel use: :func:`hold_transaction_lock`).
TAKE_WRITE_LOCK = "sandloom.take_write_lock"


async def hold_transaction_lock(
    session: AsyncSession, key: LockKey, *, form: str = "transaction_lock"
) -> None:
    """Hold the lock ``key`` in ``session``'s transaction until it ends.

    The renderer's ``lock_statement(scope="transaction", wait=True)`` where
    the database has named locks. Where it has none but its writers are
    serial (the ``transaction_locks`` feature without a statement), the
    transaction must already hold the write lock (:data:`WRITE_LOCK_HELD`;
    the session begins one if it has not yet). Anything else refuses
    (:class:`UnsupportedSqlForm`, SANDLOOM-R015) rather than run the section
    unlocked.
    """
    dialect = dialect_name(session)
    renderer = _require(dialect, form)
    lock = renderer.lock_statement(key, scope="transaction", wait=True)
    if lock is not None:
        await session.execute(lock.statement, lock.parameters)
        return
    if "transaction_locks" in renderer_features(dialect):
        connection = await session.connection()
        info = connection.info
        if info.get(WRITE_LOCK_HELD):
            return
        take = info.get(TAKE_WRITE_LOCK)
        if take is not None:
            await connection.run_sync(take)
            if info.get(WRITE_LOCK_HELD):
                return
        raise UnsupportedSqlForm(
            f"{form} outside a unit that may write (a read-only unit holds no "
            "write lock)",
            dialect,
        )
    raise UnsupportedSqlForm(form, dialect)


async def transaction_lock(key: int, *, session: AsyncSession) -> None:
    """Hold the lock ``key`` until ``session``'s transaction ends.

    Two transactions that take the same key run the code after it one at a
    time; the lock is released by the commit or the rollback, never by hand.
    ``key`` is a signed 64-bit integer the module chooses and keeps stable. A
    database without such a lock refuses rather than run the section unlocked;
    on SQLite, whose writers are serial, every unit that may write already
    holds it and a read-only unit is refused.
    """
    await hold_transaction_lock(session, key)
