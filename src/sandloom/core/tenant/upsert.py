"""Verified conflict-insert (tenant_upsert) sealing, shape checking, and admission."""

from __future__ import annotations

import weakref
from collections.abc import Callable, Mapping, Sequence
from typing import Any, NamedTuple, Protocol, runtime_checkable

from sqlalchemy import Column, bindparam
from sqlalchemy.engine import Dialect
from sqlalchemy.sql import operators
from sqlalchemy.sql.base import DialectKWArgs
from sqlalchemy.sql.dml import Insert
from sqlalchemy.sql.elements import (
    BinaryExpression,
    BindParameter,
    ClauseElement,
    ColumnClause,
    ColumnElement,
)
from sqlalchemy.sql.schema import Table
from sqlalchemy.sql.selectable import Alias

from sandloom.core.tenant.model import (
    _bound_tenant,
    _is_bound_tenant,
    _params_of,
    _reach_names,
    _tenant_column,
    _tenant_criteria_value,
    _tenant_mappers,
)
from sandloom.core.tenant.reach import ReachRecorder, _recorder_class

#: The statements :func:`sandloom.core.sql_alchemy.tenant_upsert.tenant_upsert`
#: built and is about to run, by identity: the helper's private marker, set just
#: before it executes and dropped right after. The marker alone admits nothing:
#: a marked statement is also read for the parts it was built from
#: (:func:`_tenant_upsert_shape`), rebuilt from them by the kernel's own builder and
#: admitted only when its SQL is that statement's, and checked for the bound
#: tenant in every parameter set (:func:`_tenant_upsert_admitted`). A conflict
#: insert without the marker stays refused like any other statement that names a
#: tenant table.
_UPSERTS: weakref.WeakSet[Any] = weakref.WeakSet()


#: The shape read from a marked statement, per MARKED OBJECT (``None``: it has
#: none the guard accepts), dropped with the mark. Never kept on the compiled
#: object: SQLAlchemy shares that one between statements of one cache key, and
#: the statement a compiled object was built from is not the one that runs.
_UPSERT_SHAPES: weakref.WeakKeyDictionary[Any, _UpsertShape | None] = (
    weakref.WeakKeyDictionary()
)


#: Bound-parameter name of the tenant VALUE in the ``WHERE`` of the upsert's
#: ``DO UPDATE`` (a callable bind: it reads the bound tenant at execution).
TENANT_UPSERT_PARAM = "sandloom_tenant_upsert__"


#: What ``ON CONFLICT`` names the row the insert proposed.
_EXCLUDED = "excluded"


def _seal_tenant_upsert(statement: Insert) -> None:
    _UPSERTS.add(statement)


def _unseal_tenant_upsert(statement: Insert) -> None:
    _UPSERTS.discard(statement)
    _UPSERT_SHAPES.pop(statement, None)


def _is_sealed(statement: Any) -> bool:
    try:
        return statement in _UPSERTS
    except TypeError:  # ``None`` or an object that cannot be referenced
        return False


def _tenant_upsert_where(tenant: Column[Any]) -> ColumnElement[bool]:
    """The ``WHERE`` of an upsert's ``DO UPDATE``: only a row of the bound tenant
    is ever updated. The parameter carries the tenant column's OWN type object,
    so a ``TypeDecorator`` on the column rewrites it as it rewrites the stored
    value."""
    return tenant == bindparam(
        TENANT_UPSERT_PARAM, callable_=_tenant_criteria_value, type_=tenant.type
    )


@runtime_checkable
class _OnConflictUpdate(Protocol):
    """The ``DO UPDATE`` clause of ``Insert.on_conflict_do_update``. PostgreSQL and
    SQLite build one class each with these attributes; the kernel imports no
    dialect, so the clause is read through this view."""

    inferred_target_elements: Sequence[Any] | None
    update_values_to_set: Mapping[Any, Any]
    update_whereclause: Any


def _unset(value: Any) -> bool:
    """``None``, ``False`` or an empty sequence or mapping: a slot nothing fills."""
    return (
        value is None
        or value is False
        or (isinstance(value, (Sequence, Mapping)) and not value)
    )


def _empty_beyond(node: ClauseElement, used: frozenset[str]) -> bool:
    """Every slot SQLAlchemy lists for ``node`` (``_traverse_internals``: what its
    SQL and its cache key read) outside ``used`` is unset. The shape check reads
    SQLAlchemy's own list of slots, not a list of ours, so a slot a later
    SQLAlchemy adds fails closed until it is read here."""
    for name, _kind in type(node)._traverse_internals:
        if name in used:
            continue
        # a statement's dialect options fill on read: ask for the ones it was given
        value = (
            node.dialect_kwargs
            if name == "dialect_options" and isinstance(node, DialectKWArgs)
            else getattr(node, name)
        )
        if not _unset(value):
            return False
    return True


def _is_excluded_column(value: Any, column: Column[Any], table: Table) -> bool:
    """``value`` is ``excluded.<column>``: the column of the ``excluded`` alias of
    ``table`` itself that carries ``column``'s name."""
    owner = value.table if isinstance(value, ColumnClause) else None
    return (
        isinstance(owner, Alias)
        and owner.element is table
        and owner.name == _EXCLUDED
        and value.name == column.name
    )


class _UpsertShape(NamedTuple):
    """The parts a ``tenant_upsert`` statement is built from, read from the
    statement itself: the table, its tenant column, the conflict target and the
    columns the update refreshes (in statement order)."""

    table: Table
    tenant: Column[Any]
    target: tuple[Column[Any], ...]
    update: tuple[Column[Any], ...]


#: ``canonical_tenant_upsert`` of ``sandloom.core.sql_alchemy.tenant_upsert``: the
#: one builder of the statement, ``(dialect, table, target, update)`` to the
#: statement. The helper builds with it and the cursor guard rebuilds with it
#: (``check_tenant_reach`` takes it from its caller: the kernel's layers put the
#: dialect-portable ``ON CONFLICT`` above this module).
_UpsertBuilder = Callable[
    [Dialect, Table, Sequence[Column[Any]], Sequence[Column[Any]]], Insert
]


def has_plain_columns(table: Table) -> bool:
    """Every column of ``table`` is exactly SQLAlchemy's ``Column``. A subclass
    can override how it renders (``_compiler_dispatch``), and that reaches the
    upsert's ``VALUES`` and ``excluded.<column>`` as the same text in the
    statement and in its rebuild: the rendering equality cannot rule it out."""
    return all(type(column) is Column for column in table.columns)


def _is_tenant_model_table(table: Table) -> bool:
    """``table`` is, by identity, the ``local_table`` of a ``TenantScoped`` mapper:
    a second ``Table`` of the same name (other columns, a ``TypeDecorator`` that
    rewrites the tenant) is none of them."""
    return any(mapper.local_table is table for mapper in tuple(_tenant_mappers))


def _tenant_upsert_shape(statement: Any) -> _UpsertShape | None:
    """The parts of ``statement`` when it is EXACTLY the statement
    ``tenant_upsert`` builds, else ``None``:

    * an ``INSERT`` over the ``Table`` of a ``TenantScoped`` mapper (identity),
      of plain ``Column`` objects, whose every slot but the table and its
      ``ON CONFLICT DO UPDATE`` clause is unset: no ``values()``, ``RETURNING``,
      prefix, hint, CTE, ``INSERT ... SELECT``;
    * a conflict target of columns of the table that includes ``tenant_id``
      (another tenant's row can never be the arbiter);
    * ``SET`` writes only ``excluded.<column>`` into a column of the table that
      is neither ``tenant_id`` nor part of the primary key;
    * ``WHERE <tenant_id> = :sandloom_tenant_upsert__`` is the one condition, the
      parameter typed as the column itself and read from the bound tenant.

    The parts are all the guard takes from the statement: it admits it only when
    the statement's SQL is that of the one the kernel's builder makes from them
    (:func:`_tenant_upsert_admitted`).
    """
    if not isinstance(statement, Insert):
        return None
    table = statement.table
    post = statement._post_values_clause
    # read through the protocol: a dialect's clause class is not a type the kernel knows
    clause: object = post
    tenant = _tenant_column(table) if isinstance(table, Table) else None
    if (
        tenant is None
        or not isinstance(table, Table)
        or not _is_tenant_model_table(table)
        or not has_plain_columns(table)
        or post is None
        or not isinstance(clause, _OnConflictUpdate)
        or not _empty_beyond(statement, frozenset({"table", "_post_values_clause"}))
        or not _empty_beyond(
            post,
            frozenset(
                {
                    "inferred_target_elements",
                    "update_values_to_set",
                    "update_whereclause",
                }
            ),
        )
    ):
        return None
    target = clause.inferred_target_elements or ()
    primary = {column.name for column in table.primary_key.columns}
    where = clause.update_whereclause
    if (
        not target
        or not clause.update_values_to_set
        or any(not _own_column(c, table) for c in target)
        or all(c.name != tenant.name for c in target)
        or not (
            type(where) is BinaryExpression
            and where.operator is operators.eq
            and where.left is tenant
            and type(where.right) is BindParameter
            and where.right.key == TENANT_UPSERT_PARAM
            and where.right.type is tenant.type
            and where.right.callable is _tenant_criteria_value
        )
    ):
        return None
    for column, value in clause.update_values_to_set.items():
        if (
            not _own_column(column, table)
            or column.name == tenant.name
            or column.name in primary
            or not _is_excluded_column(value, column, table)
        ):
            return None
    return _UpsertShape(
        table,
        tenant,
        tuple(target),
        tuple(clause.update_values_to_set),
    )


def _own_column(column: Any, table: Table) -> bool:
    """``column`` is a column object of ``table`` itself (under its own key)."""
    return (
        type(column) is Column
        and column.table is table
        and table.columns.get(column.key) is column
    )


def _upsert_shape_of(statement: Any) -> _UpsertShape | None:
    """:func:`_tenant_upsert_shape` of a MARKED statement, read once per object."""
    try:
        return _UPSERT_SHAPES[statement]
    except KeyError:
        shape = _tenant_upsert_shape(statement)
        _UPSERT_SHAPES[statement] = shape
        return shape


def _renders_canonically(
    statement: Any,
    shape: _UpsertShape,
    compiled: ReachRecorder,
    build: _UpsertBuilder,
) -> bool:
    """The SQL ``compiled`` holds is the SQL of the statement the kernel's builder
    makes from ``shape``, compiled the way this execution compiled it (dialect,
    column keys, ``executemany``, schema map), and the statement and its pieces
    are of the very classes of that rebuild. What a subclass of a statement or of
    a column does to the SQL (a rewritten conflict target or ``WHERE``, a
    sub-select in a ``SET`` value) is read where it lands: in the text."""
    canonical = build(compiled.dialect, shape.table, shape.target, shape.update)
    post: Any = statement._post_values_clause
    expected: Any = canonical._post_values_clause
    if type(statement) is not type(canonical) or type(post) is not type(expected):
        return False
    values, expected_values = post.update_values_to_set, expected.update_values_to_set
    if len(values) != len(expected_values) or any(
        type(value) is not type(want)
        for value, want in zip(values.values(), expected_values.values(), strict=True)
    ):
        return False
    rendered = canonical.compile(
        dialect=compiled.dialect,
        column_keys=compiled.column_keys,
        for_executemany=compiled.for_executemany,
        schema_translate_map=compiled.schema_translate_map,
    )
    return bool(rendered.string == compiled.string)


def _tenant_tables_read(
    statement: Any,
    dialect: Dialect,
    *,
    column_keys: Sequence[str],
    for_executemany: bool,
) -> frozenset[str]:
    """The ``TenantScoped`` tables the SQL of ``statement`` READS when it runs
    with parameters of these keys: what the cursor guard would find in it, asked
    before anything is sent (a column default or a type's bind expression that
    selects from a tenant table renders only with the parameters)."""
    compiled = _recorder_class(dialect.statement_compiler)(
        dialect,
        statement,
        column_keys=list(column_keys),
        for_executemany=for_executemany,
    )
    reads: set[str] = compiled.reads
    return _reach_names() & reads


def _tenant_upsert_admitted(
    context: Any,
    compiled: ReachRecorder,
    reach: frozenset[str],
    build: _UpsertBuilder | None,
) -> bool:
    """The one conflict insert the cursor admits on a tenant table: the statement
    ``tenant_upsert`` marked (:data:`_UPSERTS`), whose shape is read from THAT
    statement (``context.invoked_statement``, never from the compiled object
    another statement of its cache key made), with

    * a tenant bound and the bound tenant, exactly, as the value of the tenant
      column in every parameter set and of the ``WHERE`` parameter of the update;
    * nothing it renders reading a tenant table and the upserted table its only
      target;
    * the SQL it compiled to equal to the SQL of the statement ``build`` makes from
      the parts of that shape (:func:`_renders_canonically`).

    A marked statement that differs in any of them, and any when the caller gave
    no builder, is refused like any unapproved one."""
    statement = context.invoked_statement
    if build is None or not _is_sealed(statement):
        return False
    tid = _bound_tenant()
    if tid is None:
        return False
    shape = _upsert_shape_of(statement)
    params = _params_of(context)
    return (
        shape is not None
        and bool(params)
        and reach.isdisjoint(compiled.reads)
        and compiled.targets == {str(shape.table.name).lower()}
        and all(
            _is_bound_tenant(row.get(shape.tenant.key), tid)
            and _is_bound_tenant(row.get(TENANT_UPSERT_PARAM), tid)
            for row in params
        )
        and _renders_canonically(statement, shape, compiled, build)
    )
