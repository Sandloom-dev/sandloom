"""SQL dialect renderer contract, registry, and error/version checks.

Part of :mod:`sandloom.core.sql_alchemy.portable`; business modules import
the portable forms from :mod:`sandloom.sdk.data` and drivers from
:mod:`sandloom.driverkit`.
"""

from __future__ import annotations

import logging
import threading
import weakref
from collections.abc import Iterable, Mapping, Sequence
from importlib import metadata
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, Protocol

from sqlalchemy import (
    ColumnElement,
    Index,
    MetaData,
    Select,
)
from sqlalchemy.engine import Dialect, make_url
from sqlalchemy.orm import Session
from sqlalchemy.sql.base import Executable
from sqlalchemy.sql.dml import Insert
from sqlalchemy.types import TypeEngine

from sandloom.core.infra.capabilities import (
    DATABASE_FORM_FEATURES,
    DATABASE_RENDERER_FEATURES,
)

if TYPE_CHECKING:
    from typing import Self

    from sqlalchemy.sql.base import ReadOnlyColumnCollection
    from sqlalchemy.sql.elements import KeyedColumnElement


#: The entry-point group a database driver package names its renderer in:
#: ``<sqlalchemy dialect name> = "<module>:<renderer object>"``.
SQL_DIALECTS_GROUP = "sandloom.sql_dialects"

#: ``Index.info`` keys the forms leave on their indexes (read generically by
#: the migration environment and the DDL check, with no import of this module).
PARTIAL_WHERE = "sandloom.partial_where"
RENDERED_ON = "sandloom.rendered_on"
#: The form that made an index whose options come from the renderer's
#: ``<form>_options`` (``"fulltext_index"``, ``"prefix_index"``,
#: ``"search_index"``); a partial index is known by its condition.
INDEX_FORM = "sandloom.index_form"
#: Column names passed to a renderer's ``prefix_index_options``.
PREFIX_COLUMNS = "sandloom.prefix_columns"


class UnsupportedSqlForm(NotImplementedError):
    """The database a module runs on has no way to write a portable form."""

    code = "SANDLOOM-R015"

    def __init__(
        self,
        form: str,
        dialect: str,
        *,
        renderer: bool = True,
        feature: str | None = None,
    ) -> None:
        if renderer and feature is not None:
            why = (
                f"it needs the database feature {feature!r}, which the "
                f"{dialect!r} database's SQL dialect renderer does not declare "
                f"[{self.code}]. Run the module on a database that has it, and "
                f'declare CapabilityRequirement("database", '
                f'features=frozenset({{"{feature}"}})) so startup refuses the '
                "others (SANDLOOM-B033)"
            )
        elif renderer:
            why = (
                f"the {dialect!r} database's SQL dialect renderer does not "
                f"write it [{self.code}]"
            )
        else:
            why = (
                f"the {dialect!r} database has no SQL dialect renderer "
                f"[{self.code}]. A database driver package registers one in "
                f"the {SQL_DIALECTS_GROUP!r} entry-point group; the built-in "
                "ones (PostgreSQL, SQLite) come with the installed sandloom "
                "package"
            )
        super().__init__(f"{form}: {why}")
        self.form = form
        self.dialect = dialect
        self.feature = feature


if TYPE_CHECKING:

    class ConflictInsert(Insert):
        """An ``INSERT`` that can say what to do when the row already exists.

        The typing view of the database's own insert: ``conflict_insert``
        returns the renderer's statement, which has these methods.
        """

        @property
        def excluded(self) -> ReadOnlyColumnCollection[str, KeyedColumnElement[Any]]:
            """The row the insert proposed, for ``set_=`` and ``where=``."""

        def on_conflict_do_nothing(
            self, index_elements: Any = None, index_where: Any = None
        ) -> Self:
            """Skip the row when it conflicts on ``index_elements``."""

        def on_conflict_do_update(
            self,
            index_elements: Any = None,
            index_where: Any = None,
            set_: Any = None,
            where: Any = None,
        ) -> Self:
            """Update the existing row when it conflicts on ``index_elements``."""

else:

    class ConflictInsert(Insert):
        """For annotations only: the shape :func:`conflict_insert` returns
        (``.on_conflict_do_nothing(index_elements=, index_where=)``,
        ``.on_conflict_do_update(index_elements=, index_where=, set_=,
        where=)``, ``.excluded``). The statement itself is the database's own
        insert, not an instance of this class.

        The shape names no database: the key the row conflicts on (unique
        columns, and the predicate of a partial unique index), and either
        skip the row or update ``set_`` from the proposed row (``excluded``),
        as Django's ``bulk_create(update_conflicts=...)`` or Rails'
        ``upsert_all(unique_by:)``. Modules see only these members (the type
        checker refuses any other). A renderer returns an ``Insert`` with
        exactly this shape and compiles it its database's way: ``ON CONFLICT``
        (PostgreSQL, SQLite), ``ON DUPLICATE KEY`` or ``MERGE``; the driver
        kit's conformance tests check the shape.
        """


#: The contract major this kernel speaks. A renderer of another major is
#: refused when it loads (SANDLOOM-B025); a renderer without
#: ``contract_version`` is version 1.
SQL_DIALECT_CONTRACT = 2

#: The ``database`` capability features a renderer may declare
#: (design/infra-agnostic/spec.md, section 2), owned by the capability spec.
#: A renderer declaring anything else is refused when it loads (B025).
RENDERER_FEATURES = DATABASE_RENDERER_FEATURES

#: What a database error means to the kernel, whatever the database said.
ErrorKind = Literal[
    "unique_violation",
    "serialization_failure",
    "deadlock",
    "lock_not_available",
    "connection_lost",
    # The transaction already failed and refuses every statement until it
    # ends (PostgreSQL's 25P02); a unit shared by several reads is rerun alone.
    "transaction_aborted",
    "other",
]


#: The column types :meth:`SqlDialect.array_insert_sql` is asked for.
ARRAY_INSERT_TYPES = frozenset({"uuid", "varchar", "json", "timestamp", "integer"})

#: ``(table, bind prefix, ((column, type from ARRAY_INSERT_TYPES), ...))``.
ArrayInsert = tuple[str, str, tuple[tuple[str, str], ...]]

#: A named lock's key: a signed 64-bit integer; a pair of a signed 32-bit
#: namespace and a signed 32-bit integer or a string; or a string. A string
#: is hashed by the database itself, so every process (of any release) maps
#: it to the same lock.
LockKey = int | str | tuple[int, int] | tuple[int, str]

#: How long a lock is held: until the transaction ends, or until the session
#: (the connection) unlocks it with :meth:`SqlDialect.unlock_statement`.
LockScope = Literal["transaction", "session"]


class LockStatement(NamedTuple):
    """A lock (or unlock) statement and the parameters that carry its key.

    Run it as ``execute(lock.statement, lock.parameters)``. A renderer builds
    the statement once per lock function and key shape and binds the key at
    execution, so taking a lock per request builds nothing (its compiled
    form stays cached).
    """

    statement: Executable
    parameters: Mapping[str, Any]


_INT64 = (-(1 << 63), (1 << 63) - 1)
_INT32 = (-(1 << 31), (1 << 31) - 1)


def _is_int(value: Any, bounds: tuple[int, int]) -> bool:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and bounds[0] <= value <= bounds[1]
    )


def check_lock_key(key: Any) -> None:
    """Refuse a value that is not a :data:`LockKey` (``TypeError``)."""
    if _is_int(key, _INT64) or isinstance(key, str):
        return
    if (
        isinstance(key, tuple)
        and len(key) == 2
        and _is_int(key[0], _INT32)
        and (_is_int(key[1], _INT32) or isinstance(key[1], str))
    ):
        return
    raise TypeError(
        f"a lock key is a signed 64-bit int, a string, or a pair of a signed "
        f"32-bit namespace and a signed 32-bit int or a string; got {key!r}"
    )


def check_unit_shape(*, write: bool, read_only: bool) -> None:
    """Refuse a unit that both may write and is read-only (``ValueError``):
    :meth:`SqlDialect.begin_statement` and
    :meth:`SqlDialect.transaction_options` are never asked for one."""
    if write and read_only:
        raise ValueError("a unit that may write cannot be read-only")


#: The transaction-local setting that carries the bound tenant to the
#: database: the driver binds it at each transaction's first statement, and
#: the tenant policy of :class:`RowSecurity` compares each row with it.
TENANT_SETTING = "sandloom.tenant_id"


class RowSecurity(Protocol):
    """The SQL of database-enforced tenant isolation (contract version 2).

    A renderer whose database confines each row to the tenant its
    transaction binds returns one from :meth:`SqlDialect.row_security`.
    It writes text only: the driver runs it, binds the tenant at each
    transaction and verifies the roles at startup. ``table``, ``column``,
    ``schema`` and ``system_role`` are identifiers it checks and quotes
    (``ValueError`` for anything else).
    """

    def policy_name(self, table: str) -> str:
        """The name of ``table``'s tenant policy (what
        :meth:`table_policies` reports for a covered table)."""
        ...

    def enable_statements(
        self,
        table: str,
        *,
        column: str,
        schema: str | None,
        system_access: bool,
        system_role: str,
    ) -> list[str]:
        """The DDL that confines ``table`` to the bound tenant (re-runnable):
        rows whose ``column`` equals :data:`TENANT_SETTING`, none for an
        unset or malformed setting, and no bypass for the table's owner.
        ``system_access=True`` also lets ``system_role`` reach every tenant's
        rows of this table; without it that access is removed."""
        ...

    def disable_statements(self, table: str, *, schema: str | None) -> list[str]:
        """The DDL that reverts :meth:`enable_statements` on ``table``."""
        ...

    def bind_statement(self, placeholder: str) -> str:
        """A statement that sets :data:`TENANT_SETTING` until the transaction
        ends to the one bound parameter ``placeholder`` (the DBAPI's mark,
        such as ``$1``)."""
        ...

    def begin_and_bind(self, begin: str, value: str) -> str:
        """``begin`` (the transaction's ``BEGIN`` text) and the binding of
        ``value`` as ONE message, the value inlined: it is only ever a
        canonical UUID (hex digits and dashes) or ``''``."""
        ...

    def role_attributes(self) -> Executable:
        """Selects one row: the current role, whether it is a superuser, and
        whether it bypasses row security."""
        ...

    def privileged_memberships(self) -> Executable:
        """Selects the superuser or bypassing roles the current role can
        assume."""
        ...

    def owned_secured_tables(self) -> Executable:
        """Selects the row-secured tables the current role owns (an owner
        can switch the security off)."""
        ...

    def unconditional_policies(self) -> Executable:
        """Selects the policies without a condition that cover the current
        role (the system role's)."""
        ...

    def secured_tables(self) -> Executable:
        """Selects ``(table, enabled, forced)`` for each table named in the
        bound list ``names``."""
        ...

    def table_policies(self) -> Executable:
        """Selects ``(table, policy)`` for each policy on a table named in
        the bound list ``names``."""
        ...


class SqlDialect(Protocol):
    """What a database's SQL dialect renderer provides (contract version 2).

    Required: ``contract_version``, ``name``, ``minimum_server_version``,
    :meth:`features` and :meth:`classify_error`. A form method returns
    ``None`` for a form its database cannot write.

    Optional members write the feature forms (:data:`FEATURE_FORM_MEMBERS`).

    Optional facts, read with their default when absent
    (:func:`schema_from_models`, :func:`development_only`,
    :func:`serial_writers`, :func:`aware_times`):

    * ``schema_from_models: bool`` (default ``False``): the database takes
      its schema from the models (``metadata.create_all`` at startup), not
      from the migration chains; ``sandloom migrate`` refuses it and a file
      whose tables lag the models refuses to start (SANDLOOM-B028);
    * ``development_only: bool`` (default ``False``): the database serves
      development and tests; in production it needs the accepted risk
      ``development_database_in_prod`` and the strict profile refuses it
      (SANDLOOM-B029);
    * ``serial_writers: bool`` (default ``False``): the database has one
      writer at a time, so a second write unit of the same task would wait
      for its own caller; a nested unit of the same task on the same
      instance runs as a SAVEPOINT on the caller's connection instead and
      commits with the caller (``docs/infrastructure/database.md``);
    * ``aware_times: bool`` (default ``False``): ``DateTime(timezone=True)``
      keeps the instant of an aware time bound in any offset and its DBAPI
      returns aware values, so :class:`UtcDateTime` converts nothing either
      way (it still refuses a naive time). Without it the type binds the
      time in UTC and attaches UTC to what it reads.
    """

    #: The contract major the renderer implements (2).
    contract_version: int
    #: The SQLAlchemy dialect name it renders for.
    name: str
    #: The oldest server version it supports, or ``None`` (SANDLOOM-B030).
    minimum_server_version: tuple[int, ...] | None

    def features(self) -> frozenset[str]:
        """The ``database`` features this database can give, from
        :data:`RENDERER_FEATURES`. They depend on the dialect only, never on
        the server, so the registry's build-free preflight stays exact."""
        ...

    def classify_error(self, exc: BaseException) -> ErrorKind:
        """What ``exc`` (a SQLAlchemy ``DBAPIError`` or the driver's own
        exception) means; ``"other"`` when it is none of the kinds."""
        ...

    def case_insensitive_text(self, length: int | None) -> TypeEngine[Any] | None:
        """The column type for :class:`CaseInsensitiveText`."""
        ...

    def partial_index_options(self, where: Any) -> dict[str, Any] | None:
        """``Index`` keyword arguments that restrict it to ``where``."""
        ...

    def search_index_options(self) -> dict[str, Any] | None:
        """``Index`` keyword arguments of a substring-search index, or ``None``
        when the database has no such index."""
        ...

    def search_operand(self, column: str, case_insensitive: bool) -> str | None:
        """The SQL of one column of a substring-search index."""
        ...

    def conflict_insert(self, table: Any) -> ConflictInsert | None:
        """An insert with ``on_conflict_do_nothing`` / ``on_conflict_do_update``."""
        ...

    def greatest(self, *exprs: Any) -> ColumnElement[Any] | None:
        """The largest of ``exprs`` (PostgreSQL ``greatest``, SQLite ``max``)."""
        ...

    def id_in(
        self, column: Any, ids: Sequence[Any], *, key: str
    ) -> ColumnElement[bool] | None:
        """``column`` is one of ``ids``, bound as the parameter ``key`` so a
        prebuilt statement takes another list at execution (``{key: [...]}``)."""
        ...

    def array_insert_sql(self, inserts: Sequence[ArrayInsert]) -> str | None:
        """One SQL statement that inserts into each table of ``inserts`` the
        rows bound as one array per column (``:<prefix>_<column>``), or
        ``None`` when the database binds no arrays (the kernel then writes
        one multi-row ``INSERT`` per table). The kernel's bulk outbox and
        audit write; column types are :data:`ARRAY_INSERT_TYPES`."""
        ...

    def lock_statement(
        self, key: LockKey, *, scope: LockScope, wait: bool
    ) -> LockStatement | None:
        """The statement that takes the named lock ``key`` (check it with
        :func:`check_lock_key`) and its parameters, or ``None`` when the
        database has no such lock. Build the statement once per key shape and
        put the key in :attr:`LockStatement.parameters`: the kernel takes a
        lock per request.

        ``scope="transaction"``: held until the transaction ends;
        ``"session"``: until :meth:`unlock_statement` runs on the same
        connection. ``wait=True`` waits for the lock; ``wait=False`` never
        waits and selects one boolean, whether it locked. The kernel runs it
        on sync connections (migrations) and async sessions alike.
        """
        ...

    def unlock_statement(self, key: LockKey) -> LockStatement | None:
        """The statement that releases the session lock ``key`` (selecting
        one boolean, whether it was held) and its parameters; ``None``
        exactly when
        :meth:`lock_statement` has no session lock."""
        ...

    def for_update(
        self, stmt: Select[Any], *, skip_locked: bool, read: bool = False
    ) -> Select[Any]:
        """``stmt`` locking the rows it reads until the transaction ends:
        exclusively, or shared with ``read=True``. ``skip_locked=True`` skips
        rows another transaction holds; only a renderer that declares the
        ``skip_locked`` feature honours it, any other takes the lock waiting
        (or none at all, when its writers are serial)."""
        ...

    def relaxed_commit_clause(self) -> ColumnElement[bool] | None:
        """A ``WHERE`` term, always true, that lets the running transaction
        commit without waiting for its durable flush (the outbox's
        mark-delivered, whose loss only means a redelivery); ``None`` when the
        database has no such setting."""
        ...

    def wall_clock(self) -> str:
        """The SQL of "now, at the call": the database's clock when the
        statement runs, not when its transaction began, so rows one
        transaction writes get ordered times. It is a column's server default
        and an ORM update's value (:class:`WallClock`), and it reads back as a
        timezone-aware UTC time through :class:`UtcDateTime`."""
        ...

    def begin_statement(
        self, *, write: bool, read_only: bool, snapshot: bool
    ) -> str | None:
        """The text that begins a unit, or ``None`` for the database's plain
        ``BEGIN``. ``write``: the unit may write; ``read_only``: the database
        should refuse its writes (only a renderer that declares the
        ``readonly_transactions`` feature does); ``snapshot``: every statement
        of the unit sees one snapshot (only with the ``snapshot_reads``
        feature; the kernel refuses such a unit elsewhere, SANDLOOM-B027),
        otherwise each statement sees what was committed before it started.
        ``write`` and ``read_only`` together are refused
        (:func:`check_unit_shape`). The kernel asks once per combination and
        sends the text itself, where it begins a transaction by hand (the
        planner's optimized executor)."""
        ...

    def transaction_options(
        self, *, read_only: bool, snapshot: bool | None
    ) -> Mapping[str, Any]:
        """The SQLAlchemy execution options that make SQLAlchemy begin the
        unit :meth:`begin_statement` describes (empty: none). ``snapshot=None``
        keeps the database's default isolation; ``False`` asks for a fresh
        snapshot per statement and ``True`` for one snapshot, explicitly. An
        ``isolation_level`` equal to the connection's default changes nothing,
        and the kernel may leave it out. Where SQLAlchemy (or its DBAPI)
        begins the transaction, as in the request and read units, these
        options are the only way to shape it. Asked once per combination."""
        ...

    def row_security(self) -> RowSecurity | None:
        """The SQL of database-enforced tenant isolation, or ``None`` when
        the database has none: there ``TenantScoped`` isolation is the ORM
        guard only (application-enforced), and ``tenant_rls`` and the system
        channel are refused at startup (SANDLOOM-B026)."""
        ...


_lock = threading.RLock()
_registered: dict[str, SqlDialect] = {}
#: ``loaded``: the entry points were read (a dict, so the double-check under
#: the lock reads the current value).
_state = {"loaded": False}
#: Every index the forms made, so a renderer registered later still gives
#: them its options (a driver package may load after the models).
_indexes: weakref.WeakSet[Index] = weakref.WeakSet()


def _apply_options(index: Index, renderers: dict[str, SqlDialect]) -> None:
    where = index.info.get(PARTIAL_WHERE)
    rendered = index.info.setdefault(RENDERED_ON, set())
    form = index.info.get(INDEX_FORM)
    for name, renderer in renderers.items():
        if name in rendered:
            continue
        if where is not None:
            options = renderer.partial_index_options(where)
        elif form == "prefix_index":
            member = getattr(renderer, "prefix_index_options", None)
            cols = index.info.get(PREFIX_COLUMNS, ())
            options = None if member is None else member(cols)
        elif form is not None:
            member = getattr(renderer, f"{form}_options", None)
            options = None if member is None else member()
        else:
            options = renderer.search_index_options()
        if options is not None:
            index.dialect_kwargs.update(options)
            rendered.add(name)


class IncompatibleSqlDialect(RuntimeError):
    """A renderer this kernel cannot use (SANDLOOM-B025)."""


#: What a contract-2 renderer must have: its facts and every form (a form may
#: answer ``None``, but it must be there).
REQUIRED_MEMBERS = (
    "name",
    "minimum_server_version",
    "features",
    "classify_error",
    "case_insensitive_text",
    "partial_index_options",
    "search_index_options",
    "search_operand",
    "conflict_insert",
    "greatest",
    "id_in",
    "array_insert_sql",
    "lock_statement",
    "unlock_statement",
    "for_update",
    "relaxed_commit_clause",
    "wall_clock",
    "begin_statement",
    "transaction_options",
    "row_security",
)

#: The renderer members that write each feature form (optional members of
#: contract 2: a renderer without the feature may lack them, and its forms
#: refuse). A renderer that declares the feature must have every one
#: (SANDLOOM-B025):
#:
#: * ``array_type(item_type) -> TypeEngine | None``: the column type of
#:   :class:`Array`;
#: * ``fulltext_index_options() -> dict | None``: ``Index`` keyword arguments
#:   of a :func:`fulltext_index`;
#: * ``fulltext_document(columns, language) -> ColumnElement | None`` (a
#:   ``language`` of :data:`FULLTEXT_LANGUAGES`, mapped to the database's own
#:   configuration by the renderer): the
#:   searchable document of ``columns`` (an index expression and the left side
#:   of :func:`matches`; constants inline, never bound, so the query's
#:   expression is the index's);
#: * ``fulltext_match(document, query, language) -> ColumnElement[bool] |
#:   None``: ``document`` matches the search ``query`` (a bound text);
#: * ``json_path(column, path) -> ColumnElement[str] | None``: the scalar at
#:   ``path`` (a tuple of keys and indexes) as text, ``NULL`` when missing or
#:   JSON ``null``;
#: * ``json_contains(column, value) -> ColumnElement[bool] | None``: the JSON
#:   in ``column`` contains ``value`` (a bound JSON document);
#: * ``aggregate_list(value) -> ColumnElement | None``: the aggregate of
#:   :func:`aggregate_list` over ``value``;
#: * ``aggregate_list_type(item_type) -> TypeEngine | None``: the type the
#:   aggregate's result is read through, answering a Python list of items
#:   read as ``item_type`` (``None`` for no rows is read as ``[]``).
FEATURE_FORM_MEMBERS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "arrays": ("array_type",),
        "fulltext_search": (
            "fulltext_index_options",
            "fulltext_document",
            "fulltext_match",
        ),
        "json_path": ("json_path",),
        "json_contains": ("json_contains",),
        "list_aggregates": ("aggregate_list", "aggregate_list_type"),
    }
)

#: What a :class:`RowSecurity` must have.
ROW_SECURITY_MEMBERS = (
    "policy_name",
    "enable_statements",
    "disable_statements",
    "bind_statement",
    "begin_and_bind",
    "role_attributes",
    "privileged_memberships",
    "owned_secured_tables",
    "unconditional_policies",
    "secured_tables",
    "table_policies",
)


def _check_renderer(name: str, renderer: Any, *, source: str) -> None:
    """Refuse a renderer of another contract major, one missing a member of
    the contract, or one that declares a feature outside
    :data:`RENDERER_FEATURES` (SANDLOOM-B025)."""
    version = getattr(renderer, "contract_version", 1)
    if version != SQL_DIALECT_CONTRACT:
        raise IncompatibleSqlDialect(
            f"the SQL dialect renderer {name!r} ({source}) implements contract "
            f"version {version}; this Sandloom needs {SQL_DIALECT_CONTRACT} "
            "[SANDLOOM-B025]: upgrade the driver package"
        )
    missing = [member for member in REQUIRED_MEMBERS if not hasattr(renderer, member)]
    if missing:
        raise IncompatibleSqlDialect(
            f"the SQL dialect renderer {name!r} ({source}) lacks {missing} of "
            f"contract version {SQL_DIALECT_CONTRACT} [SANDLOOM-B025]: a form "
            "the database cannot write answers None, but it must be there"
        )
    security = renderer.row_security()
    lacking = [m for m in ROW_SECURITY_MEMBERS if not hasattr(security, m)]
    if security is not None and lacking:
        raise IncompatibleSqlDialect(
            f"the SQL dialect renderer {name!r} ({source}) answers row_security() "
            f"with an object that lacks {lacking} of contract version "
            f"{SQL_DIALECT_CONTRACT} [SANDLOOM-B025]: return None when the "
            "database has no row security"
        )
    prefix = [m for m in PREFIX_MEMBERS if callable(getattr(renderer, m, None))]
    if prefix and len(prefix) != len(PREFIX_MEMBERS):
        raise IncompatibleSqlDialect(
            f"the SQL dialect renderer {name!r} ({source}) writes {prefix} "
            f"without the rest of {list(PREFIX_MEMBERS)} [SANDLOOM-B025]: the "
            "pattern and the match that reads it come together"
        )
    if CONCURRENT_WRITERS in set(renderer.features()):
        raise IncompatibleSqlDialect(
            f"the SQL dialect renderer {name!r} ({source}) declares "
            f"{CONCURRENT_WRITERS!r} [SANDLOOM-B025]: it is derived from the "
            "serial_writers fact (a renderer without it has the feature); "
            "drop it from features()"
        )
    unknown = set(renderer.features()) - RENDERER_FEATURES
    if unknown:
        raise IncompatibleSqlDialect(
            f"the SQL dialect renderer {name!r} ({source}) declares features "
            f"{sorted(unknown)} outside the database capability's renderer "
            f"features {sorted(RENDERER_FEATURES)} [SANDLOOM-B025]"
        )
    unwritten = sorted(
        f"{feature}: {member}"
        for feature in set(renderer.features()) & set(FEATURE_FORM_MEMBERS)
        for member in FEATURE_FORM_MEMBERS[feature]
        if not callable(getattr(renderer, member, None))
    )
    if unwritten:
        raise IncompatibleSqlDialect(
            f"the SQL dialect renderer {name!r} ({source}) declares features "
            f"whose forms it does not write: {unwritten} [SANDLOOM-B025]: a "
            "renderer declares a feature form's feature only with its members"
        )


#: Optional members of contract 2, both or neither: a literal prefix filter
#: (the read planner's ``prefix=``). Without them: ``LIKE``/``ILIKE`` with a
#: backslash ``ESCAPE`` over a backslash-escaped pattern, which a database
#: whose ``LIKE`` ignores case (SQLite) answers case-insensitively.
PREFIX_MEMBERS = ("prefix_pattern", "prefix_match")


#: Derived, never declared: a renderer without ``serial_writers`` has it.
CONCURRENT_WRITERS = "concurrent_writers"


def renderer_features(dialect: str) -> frozenset[str]:
    """The features the renderer of ``dialect`` declares (empty without one),
    plus ``concurrent_writers`` unless it states ``serial_writers``: write
    transactions overlap, each holding its own row locks (what a race test
    needs). Derived from the fact, so the two never disagree; a renderer
    that lists it itself is not believed."""
    renderer = sql_dialect(dialect)
    if renderer is None:
        return frozenset()
    declared = frozenset(renderer.features()) & RENDERER_FEATURES
    declared -= {CONCURRENT_WRITERS}
    if not getattr(renderer, "serial_writers", False):
        declared |= {CONCURRENT_WRITERS}
    return declared


def schema_from_models(dialect: str) -> bool:
    """The renderer of ``dialect`` says its database takes its schema from
    the models, not the migration chains (SANDLOOM-B028). ``False`` without
    a renderer."""
    return bool(getattr(sql_dialect(dialect), "schema_from_models", False))


def development_only(dialect: str) -> bool:
    """The renderer of ``dialect`` says its database serves development and
    tests only (SANDLOOM-B029). ``False`` without a renderer."""
    return bool(getattr(sql_dialect(dialect), "development_only", False))


def serial_writers(dialect: str) -> bool:
    """The renderer of ``dialect`` says its database has one writer at a
    time: a nested write unit of the same task joins its caller's
    transaction as a SAVEPOINT. ``False`` without a renderer."""
    return bool(getattr(sql_dialect(dialect), "serial_writers", False))


def aware_times(dialect: str) -> bool:
    """The renderer of ``dialect`` says ``DateTime(timezone=True)`` keeps
    the instant and its DBAPI reads it back aware (UTC on asyncpg, the
    session's ``TimeZone`` on psycopg): :class:`UtcDateTime` converts nothing
    there. ``False`` without a renderer."""
    return bool(getattr(sql_dialect(dialect), "aware_times", False))


def skips_locked_rows(bind: Any) -> bool:
    """Whether the database of ``bind`` has ``skip_locked``: concurrent
    workers split a queue with ``FOR UPDATE SKIP LOCKED``. Without it the
    kernel's queues (the outbox relay, the saga sweep) claim a row by
    compare-and-set on its own lease column instead."""
    return "skip_locked" in renderer_features(dialect_name(bind))


def classify_error(dialect: str, exc: BaseException) -> ErrorKind:
    """What ``exc`` means on ``dialect``; ``"other"`` without a renderer."""
    renderer = sql_dialect(dialect)
    return "other" if renderer is None else renderer.classify_error(exc)


def _classified(renderer: SqlDialect, exc: BaseException) -> ErrorKind:
    """``renderer.classify_error(exc)``; ``"other"`` when the renderer itself
    raises, so it never masks the error being classified."""
    try:
        return renderer.classify_error(exc)
    except Exception:
        logging.getLogger("sandloom.sql_dialects").warning(
            "the %s renderer's classify_error raised; the error is classified as other",
            getattr(renderer, "name", "?"),
            exc_info=True,
        )
        return "other"


def is_error_kind(exc: BaseException, kind: ErrorKind) -> bool:
    """True when a registered renderer classifies ``exc``, or an error it
    wraps (``orig`` / ``__cause__`` / ``__context__``), as ``kind``.

    For a caller that holds an error and no bind (the database is not known
    there); an error path only, never per statement.
    """
    renderers = tuple(_renderers().values())
    seen: set[int] = set()
    stack: list[Any] = [exc]
    while stack:
        current = stack.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, BaseException) and any(
            _classified(renderer, current) == kind for renderer in renderers
        ):
            return True
        stack.extend(
            (
                getattr(current, "orig", None),
                getattr(current, "__cause__", None),
                getattr(current, "__context__", None),
            )
        )
    return False


class UnsupportedServerVersion(RuntimeError):
    """The server is older than its renderer supports (SANDLOOM-B030)."""


def check_server_version(dialect: Dialect) -> None:
    """Refuse a server below its renderer's minimum (SANDLOOM-B030). Called
    on the engine's first connection, when the version is known."""
    renderer = sql_dialect(dialect.name)
    minimum = None if renderer is None else renderer.minimum_server_version
    found = getattr(dialect, "server_version_info", None)
    if minimum is None or found is None:
        return
    if tuple(found[: len(minimum)]) < minimum:
        shown = ".".join(str(part) for part in found)
        needed = ".".join(str(part) for part in minimum)
        raise UnsupportedServerVersion(
            f"the {dialect.name} server is version {shown}; Sandloom needs "
            f"{needed} or newer [SANDLOOM-B030]"
        )


def register_sql_dialect(name: str, renderer: SqlDialect) -> None:
    """Register ``renderer`` for the SQLAlchemy dialect ``name``.

    A driver package normally names its renderer in the entry-point group
    instead; this is for tests and for a renderer built at run time.
    """
    _check_renderer(name, renderer, source="register_sql_dialect")
    with _lock:
        _registered[name] = renderer
        for index in list(_indexes):
            # A renderer registered again replaces the earlier one's options.
            index.info.get(RENDERED_ON, set()).discard(name)
            _apply_options(index, {name: renderer})


#: Set while this thread loads the entry points: a renderer module that uses a
#: form on import sees the renderers registered so far instead of recursing.
_loading = threading.local()


def _load_entry_points() -> None:
    if _state["loaded"] or getattr(_loading, "active", False):
        return
    _loading.active = True
    try:
        _load_entry_points_once()
    finally:
        _loading.active = False


def _load_entry_points_once() -> None:
    # Load outside the lock's critical section: a renderer module may import
    # models (which call the forms) or register itself, and must not wait on
    # a lock its own import holds. The RLock only makes publishing atomic.
    found = [
        (entry.name, entry)
        for entry in metadata.entry_points().select(group=SQL_DIALECTS_GROUP)
    ]
    loaded: dict[str, SqlDialect] = {}
    for name, entry in found:
        try:
            renderer = entry.load()
        except Exception as exc:
            raise RuntimeError(
                f"the SQL dialect renderer {name!r} ({entry.value}) in "
                f"{SQL_DIALECTS_GROUP!r} failed to load: {exc}"
            ) from exc
        _check_renderer(name, renderer, source=entry.value)
        loaded[name] = renderer
    with _lock:
        if _state["loaded"]:
            return
        for name, renderer in loaded.items():
            _registered.setdefault(name, renderer)
        for index in list(_indexes):
            _apply_options(index, _registered)
        _state["loaded"] = True


def _renderers() -> dict[str, SqlDialect]:
    _load_entry_points()
    with _lock:
        return dict(_registered)


def sql_dialect(name: str) -> SqlDialect | None:
    """The renderer for the SQLAlchemy dialect ``name``, if one is registered."""
    if _state["loaded"]:
        # The hot paths (claims, outbox writes) ask once per statement: a
        # dict read, no lock and no copy, once the entry points are read.
        return _registered.get(name)
    return _renderers().get(name)


def dialect_name(bind: Any) -> str:
    """The SQLAlchemy dialect name of ``bind``: a name, a ``Dialect``, a
    connection or engine (sync or async), or a session (sync or async)."""
    if isinstance(bind, str):
        return bind
    # A session (the hot callers pass one): its own bind is what
    # ``get_bind()`` answers without a mapper. Read on the sync session,
    # whose ``bind`` and the engine's ``dialect`` are plain attributes (the
    # async session's are proxies).
    session = getattr(bind, "sync_session", None)
    if session is None and isinstance(bind, Session):
        session = bind
    if session is not None:
        engine = session.bind
        dialect = (engine if engine is not None else session.get_bind()).dialect
    elif isinstance(bind, Dialect):
        dialect = bind
    else:
        # a connection or an engine (sync or async); else anything with
        # ``get_bind()``
        dialect = getattr(bind, "dialect", None)
        if dialect is None:
            dialect = bind.get_bind().dialect
    name: str = dialect.name
    return name


def has_sql_dialect(name: str) -> bool:
    """Whether the SQLAlchemy dialect ``name`` has a renderer."""
    return sql_dialect(name) is not None


def dialect_of_url(url: str) -> str:
    """The SQLAlchemy dialect name a database URL names (``postgresql``)."""
    return make_url(url).get_backend_name()


def unrendered_partial_indexes(
    metadata: MetaData, dialects: Iterable[str]
) -> list[str]:
    """``table.index (dialect)`` for each :func:`partial_index` that has no
    condition on one of ``dialects``: created there, it would index every row.
    Startup and the migration environment refuse on any (SANDLOOM-R015)."""
    wanted = set(dialects)
    found: list[str] = []
    for table in metadata.tables.values():
        for index in table.indexes:
            if PARTIAL_WHERE not in index.info:
                continue
            missing = wanted - set(index.info.get(RENDERED_ON, ()))
            found.extend(f"{table.name}.{index.name} ({d})" for d in sorted(missing))
    return found


def unrendered_dialect(url: str) -> str | None:
    """The dialect name of the database ``url`` when it has no renderer
    (the startup check, SANDLOOM-B024), else ``None``."""
    dialect = dialect_of_url(url)
    return None if has_sql_dialect(dialect) else dialect


def _require(dialect: str, form: str) -> SqlDialect:
    renderer = sql_dialect(dialect)
    if renderer is None:
        raise UnsupportedSqlForm(form, dialect, renderer=False)
    return renderer


def _track(index: Index) -> Index:
    with _lock:
        _indexes.add(index)
    _apply_options(index, _renderers())
    return index


def _feature_member(dialect: str, form: str, member: str) -> Any:
    """The renderer's ``member`` writing ``form`` on ``dialect``; refuses a
    database without a renderer, or whose renderer lacks the member (naming
    the form's feature when it has one)."""
    renderer = _require(dialect, form)
    found = getattr(renderer, member, None)
    if found is None:
        raise UnsupportedSqlForm(
            form, dialect, feature=DATABASE_FORM_FEATURES.get(form)
        )
    return found


def _written(element: Any, form: str, dialect: str) -> Any:
    if element is None:
        raise UnsupportedSqlForm(
            form, dialect, feature=DATABASE_FORM_FEATURES.get(form)
        )
    return element
