"""Definition-time refusals for unsafe TenantScoped models, columns, and constraints."""

from __future__ import annotations

import re
import weakref
from collections.abc import Iterable, Iterator, Sequence
from typing import Any, NoReturn

from sqlalchemy import UUID, Column, ForeignKeyConstraint, Uuid, event
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.orm import ColumnProperty, Mapper
from sqlalchemy.schema import Constraint, SchemaItem
from sqlalchemy.sql import operators, visitors
from sqlalchemy.sql.base import DialectKWArgs
from sqlalchemy.sql.elements import BinaryExpression
from sqlalchemy.sql.schema import Table
from sqlalchemy.sql.type_api import TypeEngine

from sandloom.core import error_codes
from sandloom.core.tenant.model import (
    _TENANT_COLUMN,
    _invalidate_guard_caches,
    _is_tenant_class,
    _tenant_column,
    _tenant_mappers,
)
from sandloom.core.tenant_context import UnsafeTenantOperationError

# --------------------------------------------------------------------------- #
# Definition-time refusals: what the DATABASE does with a plain INSERT
# --------------------------------------------------------------------------- #
# The cursor guard keeps a statement inside the bound tenant. It cannot see what
# the database does with an INSERT whose every value is the bound tenant's: a
# conflict clause that deletes the row holding a key (SQLite ``ON CONFLICT
# REPLACE``), a foreign key that locks and probes a parent row of another tenant,
# a column type that rewrites the tenant as it is bound. A model that declares
# one is refused when it is defined (ADR-0018, decision 7): the mapper check
# covers every table of a TenantScoped mapper, the attach listeners a constraint
# or a column added to such a table afterwards.


class UnsafeTenantModelError(UnsafeTenantOperationError):
    """A ``TenantScoped`` model, or a table it maps, declares what the tenant
    guard cannot keep inside one tenant: SANDLOOM-R019 (a ``REPLACE`` conflict
    clause), SANDLOOM-R020 (a foreign key to another tenant table that does not
    pair ``tenant_id`` on both sides), SANDLOOM-R021 (a tenant column that is not
    one plain mapped ``Column`` of exactly SQLAlchemy's ``Uuid`` type). Raised when
    the model is defined, before any row exists."""

    sandloom_code: str

    def __init__(self, code: str, message: str) -> None:
        self.sandloom_code = code
        super().__init__(f"{message}. {error_codes.fix_line(code)}")


_REPLACE = re.compile(r"\bREPLACE\b", re.IGNORECASE)


#: The exact types a tenant column may have: SQLAlchemy's own ``Uuid`` (``UUID``
#: is its PostgreSQL spelling). The guard binds a plain ``uuid.UUID``; any other
#: class (a ``TypeDecorator``, a ``UserDefinedType``, a subclass) may process it.
_PLAIN_TENANT_TYPES: tuple[type, ...] = (Uuid, UUID)


#: Tables of every TenantScoped mapper, held weakly, each with the NAME of its
#: tenant column: the column the attribute ``tenant_id`` maps, in the table that
#: holds it (``tenant_id``, or ``org_id`` for ``mapped_column("org_id")``). The
#: attach listeners ask it for each constraint and column of every table the
#: process defines, so it is a plain lookup that no new mapper invalidates. A table
#: with no name is the table of a joined subclass: a tenant table all the same, on
#: which no key can pair the tenant.
_known_tenant_tables: weakref.WeakKeyDictionary[Table, frozenset[str]] = (
    weakref.WeakKeyDictionary()
)


#: The table that holds the tenant column of the hierarchy a joined subclass table
#: belongs to: the base table a key to the subclass must target instead.
_tenant_homes: weakref.WeakKeyDictionary[Table, Table] = weakref.WeakKeyDictionary()


#: A joined subclass table and the table it inherits from: the pair its inherit key
#: joins, the one key between tenant tables that needs no tenant column.
#: A single-table subclass shares its parent's table and records nothing.
_inherited_tables: weakref.WeakKeyDictionary[Table, Table] = weakref.WeakKeyDictionary()


#: The column pairs ``(child column, parent column)`` of the inherit condition of a
#: joined subclass table: the one foreign key that needs no tenant column is the
#: one whose pairs are exactly these.
_inherit_pairs: weakref.WeakKeyDictionary[Table, frozenset[tuple[str, str]]] = (
    weakref.WeakKeyDictionary()
)


#: The TenantScoped tables by lower-cased name (the guard matches tables by name,
#: never by identity: a name may be two ``Table`` objects).
_tenant_tables_named: dict[str, weakref.WeakSet[Table]] = {}


#: The TenantScoped tables that declare a foreign key to a table, by the lower-cased
#: name of the table referenced, whether it is defined yet or not: the parent
#: defined second finds the keys that were waiting for it here, so a new mapper costs
#: its own keys and the ones that point at it, never a scan of every tenant table.
_referencing: dict[str, weakref.WeakSet[Table]] = {}


def _conflict_owners(table: Table) -> Iterator[tuple[str, DialectKWArgs]]:
    for column in table.columns:
        yield f"column {column.name}", column
    for constraint in table.constraints:
        yield f"constraint {constraint.name or type(constraint).__name__}", constraint
    for index in table.indexes:
        yield f"index {index.name}", index


def _conflict_options(
    owners: Iterable[tuple[str, DialectKWArgs]],
) -> Iterator[tuple[str, str, object]]:
    """Every ``<dialect>_on_conflict*`` option of ``owners``, as ``(owner, option,
    value)``: SQLite's ``sqlite_on_conflict`` (primary key and unique
    constraints) and ``sqlite_on_conflict_primary_key`` / ``_unique`` /
    ``_not_null`` (columns) are the ones there are."""
    for label, owner in owners:
        for option in owner.dialect_kwargs:
            if option.partition("_")[2].startswith("on_conflict"):
                yield label, option, owner.dialect_kwargs[option]


def declared_conflict_options(table: Table) -> list[str]:
    """The ``<dialect>_on_conflict*`` options a column, a constraint or an index
    of ``table`` declares, as ``"<owner>: <option>"``, whatever their value: such a
    conflict is resolved before ``ON CONFLICT DO UPDATE`` sees it."""
    return [
        f"{label}: {option}"
        for label, option, _ in _conflict_options(_conflict_owners(table))
    ]


def _replace_clauses(owners: Iterable[tuple[str, DialectKWArgs]]) -> list[str]:
    """The ``on_conflict`` options of ``owners`` whose value is, or contains, the
    word ``REPLACE`` (any case): SQLite renders the value as text after ``ON
    CONFLICT``, so the spelling is the author's."""
    return [
        f"{label}: {option}={value}"
        for label, option, value in _conflict_options(owners)
        if _REPLACE.search(str(value))
    ]


def _plain_tenant_type(column_type: TypeEngine[Any]) -> bool:
    """``column_type`` is exactly SQLAlchemy's ``Uuid`` and so is every dialect
    variant of it (``Uuid().with_variant(Hex(), "sqlite")`` rewrites the tenant on
    SQLite only)."""
    return type(column_type) in _PLAIN_TENANT_TYPES and all(
        _plain_tenant_type(variant) for variant in column_type._variant_mapping.values()
    )


def _describe(column: Column[Any]) -> str:
    name = f"{column.table.name}.{column.name}"
    if column.name == _TENANT_COLUMN:
        return name
    return f"{name} (the {_TENANT_COLUMN} attribute)"


def _tenant_column_names(table: Table) -> frozenset[str]:
    return _known_tenant_tables.get(table, frozenset())


def _tenant_home(table: Table) -> Table:
    """The table that holds the tenant column ``table`` belongs to: the table
    itself, or the base table of a joined subclass table."""
    return _tenant_homes.get(table, table)


def _tenant_name(table: Table) -> str:
    """The name of the tenant column of the hierarchy of ``table``, for the fix the
    error gives: ``tenant_id``, else the name the attribute ``tenant_id`` maps."""
    names = _tenant_column_names(_tenant_home(table))
    return _TENANT_COLUMN if _TENANT_COLUMN in names or not names else min(names)


def _mapped_tenant_column(
    mapper: Mapper[Any], tables: Sequence[Table]
) -> tuple[Column[Any] | None, str]:
    """The ONE column the attribute ``tenant_id`` of a TenantScoped ``mapper`` maps,
    or what is wrong with it. The guard, the foreign-key check and the type check
    all start from this column, so what they cannot find a column in is refused: a
    ``synonym``, a ``hybrid_property``, an expression (``column_property`` over a
    function), a comparator of its own, a column of a table the model does not map
    (a concrete subclass that leaves it out), a table whose column called
    ``tenant_id`` is another one than the mapped one (the cursor guard finds the
    column by NAME)."""
    try:
        prop = mapper.get_property(_TENANT_COLUMN)
    except InvalidRequestError:
        return None, (
            f"the attribute {_TENANT_COLUMN} maps no column (a hybrid_property, a "
            "plain descriptor, or a subclass that does not map the column)"
        )
    if not isinstance(prop, ColumnProperty):
        return None, (
            f"the attribute {_TENANT_COLUMN} is a {type(prop).__name__}, not a "
            "mapped column"
        )
    if prop.comparator_factory is not ColumnProperty.Comparator:
        return None, f"the attribute {_TENANT_COLUMN} has a comparator of its own"
    column = prop.columns[0]
    if (
        len(prop.columns) != 1
        or not isinstance(column, Column)
        or not any(column.table is table for table in tables)
    ):
        return None, (
            f"the attribute {_TENANT_COLUMN} maps {len(prop.columns)} column "
            f"element(s) ({', '.join(type(c).__name__ for c in prop.columns)}), not "
            "exactly one Column of the tables of the model"
        )
    for table in tables:
        named = _tenant_column(table)
        if named is not None and named is not column:
            return None, (
                f"{table.name} has a column called {_TENANT_COLUMN} that the "
                f"attribute {_TENANT_COLUMN} does not map"
            )
    return column, ""


def _inherit_condition_pairs(
    mapper: Mapper[Any], child: Table, parent: Table
) -> frozenset[tuple[str, str]]:
    """The ``(child column, parent column)`` pairs of the inherit condition of the
    joined subclass ``mapper``, empty unless every pair is a primary key column of
    ``child`` and the matching primary key column of ``parent``."""
    condition = mapper.inherit_condition
    if condition is None:
        return frozenset()
    pairs: set[tuple[str, str]] = set()
    for clause in visitors.iterate(condition):
        if (
            isinstance(clause, BinaryExpression)
            and clause.operator is operators.eq
            and isinstance(clause.left, Column)
            and isinstance(clause.right, Column)
        ):
            for column, referred in (
                (clause.left, clause.right),
                (clause.right, clause.left),
            ):
                if column.table is child and referred.table is parent:
                    pairs.add((column.name, referred.name))
    child_keys = {column.name for column in child.primary_key}
    parent_keys = {column.name for column in parent.primary_key}
    if any(c not in child_keys or p not in parent_keys for c, p in pairs):
        return frozenset()
    return frozenset(pairs)


def _note_tenant_tables(mapper: Mapper[Any], tables: Sequence[Table]) -> None:
    """Record ``tables`` as the tables of a TenantScoped mapper: each with the name
    of the tenant column it holds, a joined subclass table with its base table and
    with the table it inherits from."""
    column, _ = _mapped_tenant_column(mapper, tables)
    inherited = mapper.inherits.local_table if mapper.inherits is not None else None
    for table in tables:
        names = set(_tenant_column_names(table))
        if column is not None and column.table is table:
            names.add(column.name)
        elif column is not None:
            _tenant_homes[table] = column.table
        if (
            isinstance(inherited, Table)
            and table is mapper.local_table
            and not mapper.single
            and inherited is not table
        ):
            _inherited_tables[table] = inherited
            _inherit_pairs[table] = _inherit_condition_pairs(mapper, table, inherited)
        _known_tenant_tables[table] = frozenset(names)
        _tenant_tables_named.setdefault(table.name.lower(), weakref.WeakSet()).add(
            table
        )


def _tenant_type_problems(column: Column[Any]) -> list[str]:
    """The tenant ``column`` when its type is not plain: the criterion and the flush
    bind the tenant through it."""
    if _plain_tenant_type(column.type):
        return []
    return [f"{_describe(column)} has type {column.type!r}"]


def _referred(constraint: ForeignKeyConstraint) -> tuple[str, list[str]]:
    """The lower-cased name of the table ``constraint`` references and the keys of
    its referred columns, read from the specs (``"schema.table.column"``): a
    foreign key to a table not defined yet names it all the same, and the guard
    matches tables by name."""
    specs = [element.target_fullname.split(".") for element in constraint.elements]
    return specs[0][-2].lower(), [spec[-1] for spec in specs]


def _keeps_the_tenant(
    constraint: ForeignKeyConstraint, child: Table, parent: Table
) -> bool:
    """``constraint`` pairs the tenant column of ``child`` with the tenant column
    of ``parent``: a row can only reference a parent of its own tenant."""
    child_names = _tenant_column_names(child)
    parent_names = _tenant_column_names(parent)
    for element in constraint.elements:
        referred = parent.c.get(element.target_fullname.split(".")[-1])
        if (
            element.parent.name in child_names
            and referred is not None
            and referred.name in parent_names
        ):
            return True
    return False


def _is_inherit_key(constraint: ForeignKeyConstraint, child: Table) -> bool:
    """``constraint`` is the key a joined subclass table ``child`` has on the table
    it inherits from: its primary key to the primary key of that table, the very
    column pairs of the mapper's inherit condition. The row it joins is the one the
    same flush wrote, so it is the one foreign key between tenant tables that needs
    no tenant column."""
    inherited = _inherited_tables.get(child)
    if inherited is None:
        return False
    pairs = frozenset(
        (element.parent.name, element.target_fullname.split(".")[-1])
        for element in constraint.elements
    )
    return (
        _referred(constraint)[0] == inherited.name.lower()
        and bool(pairs)
        and pairs == _inherit_pairs.get(child)
    )


def _inherits_from(table: Table, ancestor: Table) -> bool:
    """``table`` is the table of a mapper that inherits ``ancestor``, directly or
    through other mappers."""
    seen: set[Table] = set()
    current = _inherited_tables.get(table)
    while current is not None and current not in seen:
        if current is ancestor:
            return True
        seen.add(current)
        current = _inherited_tables.get(current)
    return False


def _no_tenant_column(table: Table, home: Table, action: str) -> str:
    """Why a key cannot pair the tenant on ``table``, a table of a TenantScoped
    hierarchy that holds no tenant column: the one of the hierarchy is in ``home``,
    which is the base table of a joined subclass, or, when a tenant model inherits
    a model that is no tenant model, the subclass table that adds the column."""
    if _inherits_from(table, home):
        return (
            f"{table.fullname} is the table of a joined subclass and has no tenant "
            f"column, so {action} its base table {home.fullname}"
        )
    return (
        f"{table.fullname} is the base table of a tenant subclass and has no tenant "
        f"column, so {action} the subclass table {home.fullname} that holds it"
    )


def _foreign_key_problem(
    child: Table, constraint: ForeignKeyConstraint, parent: Table
) -> str:
    """What is wrong with ``constraint`` of tenant table ``child`` to tenant table
    ``parent``, and the composite key that replaces it. The tables are named as
    declared (schema included): the text is meant to be copied. A table of a
    joined hierarchy without a tenant column: the key moves to the table that
    holds it, and a key to it targets that table."""
    local = [element.parent.name for element in constraint.elements]
    targets = _referred(constraint)[1]
    own_home, parent_home = _tenant_home(child), _tenant_home(parent)
    own, theirs = _tenant_name(child), _tenant_name(parent)
    keys, refs = ", ".join(local), ", ".join(targets)
    target = parent_home.fullname
    problem = (
        f"{child.fullname}({keys}) -> {parent.fullname}({refs}) must be the "
        f"composite key ({own}, {keys}) -> {target}({theirs}, {refs}): "
        f"ForeignKeyConstraint({[own, *local]}, "
        f"{[f'{target}.{c}' for c in (theirs, *targets)]}), with "
        f"UniqueConstraint({', '.join(map(repr, (theirs, *targets)))}) on {target}"
    )
    if own_home is not child:
        problem += "; " + _no_tenant_column(child, own_home, "declare the key on")
    if parent_home is not parent:
        problem += "; " + _no_tenant_column(
            parent, parent_home, "a key to it must target"
        )
    return problem


def _foreign_key_problems(
    pairs: Iterable[tuple[Table, ForeignKeyConstraint]],
) -> list[str]:
    """The ``(table, constraint)`` pairs whose foreign key references a TenantScoped
    table (a joined subclass table included) without pairing the tenant column of
    both: each with the key that replaces it. Only the inherit key of a joined
    subclass is exempt."""
    problems: set[str] = set()
    for child, constraint in pairs:
        if _is_inherit_key(constraint, child):
            continue
        for parent in list(_tenant_tables_named.get(_referred(constraint)[0], ())):
            if not _keeps_the_tenant(constraint, child, parent):
                problems.add(_foreign_key_problem(child, constraint, parent))
                break
    return sorted(problems)


def _note_reference(table: Table, constraint: ForeignKeyConstraint) -> None:
    """Remember that tenant ``table`` has a foreign key to a table, defined or not
    yet: a parent defined later finds it."""
    _referencing.setdefault(_referred(constraint)[0], weakref.WeakSet()).add(table)


def _foreign_keys_involving(
    new: Iterable[Table],
) -> list[tuple[Table, ForeignKeyConstraint]]:
    """Every foreign key of the ``new`` TenantScoped tables, and every one of a
    tenant table defined earlier that points at one of them: whichever of the two
    tables is defined second runs the check, so the order of the model files decides
    nothing, and a mapper costs its own keys plus the ones that point at it."""
    pairs: list[tuple[Table, ForeignKeyConstraint]] = []
    for table in new:
        for constraint in table.foreign_key_constraints:
            _note_reference(table, constraint)
            pairs.append((table, constraint))
        name = table.name.lower()
        for child in list(_referencing.get(name, ())):
            pairs.extend(
                (child, constraint)
                for constraint in child.foreign_key_constraints
                if _referred(constraint)[0] == name
            )
    return pairs


def _refuse_replace(subject: str, clauses: Sequence[str]) -> None:
    if clauses:
        raise UnsafeTenantModelError(
            "SANDLOOM-R019",
            f"{subject} declares a REPLACE conflict clause ({', '.join(clauses)}): "
            "SQLite's ON CONFLICT REPLACE deletes the row that holds the key "
            "whichever tenant owns it, so a plain INSERT of one tenant would delete "
            "a row of another",
        )


def _refuse_foreign_keys(problems: Sequence[str]) -> None:
    if problems:
        raise UnsafeTenantModelError(
            "SANDLOOM-R020",
            "a foreign key between TenantScoped tables does not pair tenant_id on "
            "both sides, so a plain INSERT of one tenant may reference, lock and "
            "probe a parent row of another: " + "; ".join(problems),
        )


def _refuse_tenant_type(subject: str, problems: Sequence[str]) -> None:
    if problems:
        raise UnsafeTenantModelError(
            "SANDLOOM-R021",
            f"{subject}: {', '.join(problems)}; the tenant column of a TenantScoped "
            "model must be exactly SQLAlchemy's Uuid, because a type that processes "
            "the value (a TypeDecorator, a UserDefinedType, a variant of one) can "
            "write a tenant other than the one the guard bound",
        )


def _refuse_tenant_shape(subject: str, problem: str) -> NoReturn:
    raise UnsafeTenantModelError(
        "SANDLOOM-R021",
        f"{subject}: {problem}; a TenantScoped model must map its tenant column "
        "through the attribute tenant_id as one plain Column of its own tables "
        "(no synonym, hybrid_property, expression or comparator of its own): the "
        "tenant guard and the foreign-key check find the column through it",
    )


def _refuse_unsafe_tenant_model(mapper: Mapper[Any]) -> None:
    """Refuse a TenantScoped mapper whose tenant column is not one plain mapped
    column of the plain ``Uuid`` type, whose tables declare a REPLACE conflict
    clause, or that has a foreign key to a TenantScoped table not pairing
    ``tenant_id`` on both sides."""
    tables = [table for table in mapper.tables if isinstance(table, Table)]
    model = mapper.class_.__name__
    column, problem = _mapped_tenant_column(mapper, tables)
    if column is None:
        _refuse_tenant_shape(model, problem)
    else:
        _refuse_tenant_type(model, _tenant_type_problems(column))
    _refuse_replace(
        model,
        [
            f"{table.name} {clause}"
            for table in tables
            for clause in _replace_clauses(_conflict_owners(table))
        ],
    )
    _refuse_foreign_keys(_foreign_key_problems(_foreign_keys_involving(tables)))


@event.listens_for(Constraint, "after_parent_attach", propagate=True)
def _refuse_unsafe_constraint(constraint: Constraint, parent: SchemaItem) -> None:
    """A constraint added to the table of a TenantScoped model after the model was
    defined (``Model.__table__.append_constraint(...)``): the mapper check ran
    before it existed. The constraint stays on the ``Table`` object the error is
    raised for; the process is not meant to go on with it."""
    if not isinstance(parent, Table) or parent not in _known_tenant_tables:
        return
    label = f"constraint {constraint.name or type(constraint).__name__}"
    _refuse_replace(parent.name, _replace_clauses([(label, constraint)]))
    if isinstance(constraint, ForeignKeyConstraint):
        _note_reference(parent, constraint)
        _refuse_foreign_keys(_foreign_key_problems([(parent, constraint)]))


@event.listens_for(Column, "after_parent_attach", propagate=True)
def _refuse_unsafe_column(column: Column[Any], parent: SchemaItem) -> None:
    """A column added to the table of a TenantScoped model after the model was
    defined: a ``REPLACE`` option of its own, or a tenant column of another type
    (a ``tenant_id``, or the column the attribute ``tenant_id`` maps)."""
    if not isinstance(parent, Table) or parent not in _known_tenant_tables:
        return
    if column.name == _TENANT_COLUMN:
        _known_tenant_tables[parent] = _tenant_column_names(parent) | {_TENANT_COLUMN}
    _refuse_replace(parent.name, _replace_clauses([(f"column {column.name}", column)]))
    if column.name in _tenant_column_names(parent) and not _plain_tenant_type(
        column.type
    ):
        _refuse_tenant_type(
            parent.name, [f"{_describe(column)} has type {column.type!r}"]
        )


@event.listens_for(Mapper, "after_mapper_constructed")
def _note_tenant_mapper(mapper: Mapper[Any], class_: type) -> None:
    """A new TenantScoped mapper (declarative or imperative) changes the table
    set the guard matches by: drop the memoized sets and verdicts. It is then
    refused when its tables declare what the guard cannot keep inside a tenant
    (SANDLOOM-R019..R021). The mapper stays registered either way: a refused
    model's table is still a tenant table."""
    if _is_tenant_class(class_):
        _tenant_mappers.add(mapper)
        _note_tenant_tables(
            mapper, [table for table in mapper.tables if isinstance(table, Table)]
        )
        _invalidate_guard_caches()
        _refuse_unsafe_tenant_model(mapper)
