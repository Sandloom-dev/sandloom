"""ORM/cursor guard hooks, flush verification, legacy bulk guard, and installation."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy import event, inspect
from sqlalchemy.orm import Mapper, Session, SessionTransaction
from sqlalchemy.sql.compiler import Compiled
from sqlalchemy.sql.dml import Delete, Insert, Update
from sqlalchemy.sql.elements import TextClause
from sqlalchemy.sql.schema import Table

from sandloom.core.tenant import model as _model
from sandloom.core.tenant.model import (
    _CRITERION,
    _SCOPED_TEXT_APPROVAL,
    _STAMP,
    _TRUSTED,
    TENANT_CRITERIA_PARAM,
    TenantScoped,
    _adopt_bound_tenant,
    _approve,
    _bound_tenant,
    _build_tenant_criteria,
    _flush_window,
    _FlushWindow,
    _is_bound_tenant,
    _is_tenant_class,
    _missing_tenant,
    _model_names,
    _params_of,
    _pending_inserts,
    _plain_uuid,
    _reach_names,
    _statement_kind,
    _supplies_tenant_id,
    _tenant_column,
    _tenant_names,
    _tenant_tables,
)
from sandloom.core.tenant.reach import (
    ReachRecorder,
    _approval_admitted,
    _check_unrecorded,
    _mapper_sql_reaches_raw_tenant,
    _mapper_table_names,
    _references_tenant_scoped,
    _row_keys,
    _scoped_text_param,
    _shown,
    _unsafe_core_reference,
    _verdict_key,
)
from sandloom.core.tenant.upsert import _tenant_upsert_admitted, _UpsertBuilder
from sandloom.core.tenant_context import (
    TenantMismatchError,
    UnsafeTenantOperationError,
    _current_tenant,
    bypass_active,
    current_tenant_id,
)


def _flush_write_admitted(
    context: Any,
    compiled: ReachRecorder,
    names: frozenset[str],
    reach: frozenset[str],
) -> bool:
    """A flush write of rows the mapper events verified: an ALLOWLIST, every
    part of the statement must be accounted for.

    * a flush is running, a tenant is bound, and the statement is the plain Core
      INSERT / UPDATE / DELETE the persistence layer builds
      (:attr:`ReachRecorder.persistence_shaped`), not one a column default or an
      event listener wrote on the flush connection;
    * nothing it renders READS a tenant table (a default or ``onupdate``
      subquery would) or names one no scan can read;
    * it is written over a ``Table`` OBJECT of a mapper whose event verified a row
      of this flush (a second ``Table`` of the same name, with other columns or
      another primary key, is none of them);
    * an INSERT writes a table a verified insert of this flush writes and, where
      that table has a ``tenant_id`` column, carries it EXPLICITLY, equal to the
      bound tenant, in every parameter set (a missing or computed value is no
      value);
    * an UPDATE / DELETE pins its rows by primary key (``pk = :param``, the
      column's own type) and every parameter set names a ``(table, primary key)``
      the events verified in this flush; an UPDATE never sets another tenant's
      ``tenant_id``;
    * an INSERT / UPDATE never carries values of its own that name the
      ``tenant_id`` column (:func:`_supplies_tenant_id`): the persistence layer
      sets it through the parameters the checks above read.
    """
    window = _flush_window.get()
    if (
        window is None
        or not compiled.persistence_shaped
        or not reach.isdisjoint(compiled.reads)
    ):
        return False
    tid = _bound_tenant()
    if tid is None:
        return False
    params = _params_of(context)
    statement = compiled.statement
    if not params or not isinstance(statement, (Insert, Update, Delete)):
        return False
    table = statement.table
    if isinstance(statement, Insert):
        if (
            not isinstance(table, Table)
            or table not in window.tables
            or not (compiled.targets & names)
            <= {str(verified.name).lower() for verified in window.tables}
            or _supplies_tenant_id(statement)
        ):
            return False
        tenant = _tenant_column(table)
        return tenant is None or all(
            _is_bound_tenant(row.get(tenant.key), tid) for row in params
        )
    pins = compiled.row_pins
    if (
        pins is None
        or not isinstance(table, Table)  # row_pins is only set for a plain Table
        or (isinstance(statement, Update) and _supplies_tenant_id(statement))
    ):
        return False
    tenant = _tenant_column(table)
    return all(
        all(key in row for key in pins)
        and (table, tuple(row[key] for key in pins)) in window.rows
        and (
            not isinstance(statement, Update)
            or tenant is None
            or tenant.key not in row
            or _is_bound_tenant(row[tenant.key], tid)
        )
        for row in params
    )


def check_tenant_reach(
    context: Any,
    compiled: Compiled,
    *,
    upsert_builder: _UpsertBuilder | None = None,
) -> None:
    """Refuse, at the cursor, a statement that reaches a tenant table unscoped.

    The ``do_orm_execute`` guard sees what a caller hands the session; SQL also
    reaches the cursor from places it never sees: ``session.connection()`` and
    ``ctx.connection`` Core calls, the persistence layer's own statements (a
    flush, the legacy ``bulk_*`` paths), SQL the mapper renders on its own
    (``column_property``, ``secondary``), column defaults. So the rule sits
    where every statement ends up, on the rendered SQL: outside ``unscoped()``
    a statement that names a tenant table (:func:`_tenant_names`) is admitted
    only when

    * the ORM guard approved THIS statement (:data:`_APPROVED`, matched against
      ``context.invoked_statement``): it attached the tenant criterion, verified
      a column load, or the caller sent its own ``text()`` (their
      responsibility: ``scoped()`` / the ``unsafe-tenant-sql`` check / RLS); or
    * it is a flush write of rows the mapper events verified
      (:func:`_flush_write_admitted`); or
    * it is the upsert ``tenant_upsert`` marked and built, for the bound tenant
      (:func:`_tenant_upsert_admitted`): the one conflict insert admitted on a
      tenant table. ``upsert_builder`` is the helper's builder of that statement,
      which the guard rebuilds it with; without one, no conflict insert is
      admitted.

    A criterion approval also needs the criterion's bound parameter to hold the
    bound tenant: a caller-supplied value never wins, a missing one is refused.
    A statement the recorder did not compile (a DDL element, a compiled object
    from another dialect) is no ``ReachRecorder``: its rendered SQL is read
    whole (:func:`_check_unrecorded`). A statement that names no tenant table
    costs two set checks.
    """
    reach = _reach_names()
    if not reach:
        return
    if not isinstance(compiled, ReachRecorder):
        _check_unrecorded(compiled, reach)
        return
    if reach.isdisjoint(compiled.reads) and reach.isdisjoint(compiled.targets):
        return
    if bypass_active():
        return
    if _approval_admitted(context):
        return
    if _tenant_upsert_admitted(context, compiled, reach, upsert_builder):
        return
    names = _tenant_names()
    if _flush_write_admitted(context, compiled, names, reach):
        return
    shown = _shown(reach & (compiled.reads | compiled.targets))
    if _current_tenant.get() is None:
        raise _missing_tenant("a statement", shown)
    raise UnsafeTenantOperationError(
        f"a statement that reaches TenantScoped table {shown} ran outside the tenant "
        "guard (the ORM execute guard did not approve this statement: Core on "
        "session.connection(), a column default or a mapper-level SQL expression "
        "reading the table, a statement through a connection, a statement a later "
        "do_orm_execute listener replaced). Use ORM statements over the entity, or "
        "explicit unscoped() for trusted system access"
    )


def _mutation_keys(state: Any) -> set[str]:
    """Column names a bulk UPDATE would SET (all statement + param forms)."""
    stmt = state.statement
    keys: list[Any] = list((getattr(stmt, "_values", None) or {}).keys())
    keys.extend(k for k, _ in (getattr(stmt, "_ordered_values", None) or ()))
    for row in getattr(stmt, "_multi_values", None) or ():
        for values in row:
            if isinstance(values, (dict, Mapping)):
                keys.extend(values.keys())
    params = state.parameters
    rows = params if isinstance(params, (list, tuple)) else [params]
    for row in rows:
        if isinstance(row, (dict, Mapping)):
            keys.extend(row.keys())
    names: set[str] = set()
    for key in keys:
        if isinstance(key, str):
            names.add(key)
        else:
            for attr in ("key", "name"):
                value = getattr(key, attr, None)
                if isinstance(value, str):
                    names.add(value)
    return names


def _reject_unsafe_bulk_mutation(state: Any) -> None:
    """Refuse ORM bulk UPDATE/DELETE forms that bypass tenant ownership.

    * any form that SETs ``tenant_id`` (``.values()``, ``.ordered_values()``,
      or the per-row parameters of a bulk-by-primary-key UPDATE);
    * ORM bulk UPDATE/DELETE *by primary key* (``session.execute(update(M),
      [{"id": ..., ...}])``): it is an executemany keyed on the PK alone, so
      loader criteria cannot scope it — another tenant's row would be written
      by id. Use a criteria UPDATE (``update(M).where(...).values(...)``,
      auto-scoped) or explicit ``unscoped()`` system code.
    """
    if state.is_update and "tenant_id" in _mutation_keys(state):
        raise UnsafeTenantOperationError(
            "bulk UPDATE cannot change TenantScoped.tenant_id"
        )
    params = state.parameters
    if isinstance(params, (list, tuple)) and len(params) > 0:
        raise UnsafeTenantOperationError(
            "ORM bulk UPDATE/DELETE by primary key of TenantScoped models "
            "cannot be tenant-scoped; use a criteria update(...).where(...) or "
            "explicit unscoped() for trusted system code"
        )


_original_identity_lookup: Any = None


_original_flush: Any = None


def _stamp_of(instance: Any) -> uuid.UUID | None:
    """The ``tenant_id`` ``instance`` was read from the database with (or
    inserted by a verified flush); ``None`` for any other instance."""
    stamp: uuid.UUID | None = inspect(instance).info.get(_STAMP)
    return stamp


def _install_identity_map_guard() -> None:
    """Make every identity-map hit honour the bound tenant.

    ``Session.get``, ``Query.get``, ``get_one`` and a many-to-one lazy load all
    ask ``Session._identity_lookup`` first and return what it finds WITHOUT
    emitting SQL (so ``do_orm_execute`` never runs) — e.g. an object loaded
    earlier in the same session under ``unscoped()``. For a TenantScoped hit
    this re-checks ownership: no bound tenant → ``MissingTenantError`` (fail
    closed, as the SQL path does); an instance whose database ``tenant_id`` is
    not the bound tenant (another tenant's, or a forged one with no such stamp)
    → ``None``, so the caller falls through to the scoped SQL load, which returns
    exactly what the auto-filtered query returns. ``unscoped()`` skips the check.
    """
    global _original_identity_lookup
    if _original_identity_lookup is not None:
        return
    original = Session._identity_lookup
    _original_identity_lookup = original

    def _identity_lookup(self: Session, mapper: Any, *args: Any, **kwargs: Any) -> Any:
        instance = original(self, mapper, *args, **kwargs)
        if not isinstance(instance, TenantScoped) or bypass_active():
            return instance
        tid = _bound_tenant()
        if tid is None:
            raise _missing_tenant(
                f"an identity lookup of {type(instance).__name__}",
                type(instance).__name__,
            )
        return instance if _is_bound_tenant(_stamp_of(instance), tid) else None

    _identity_lookup.__doc__ = original.__doc__
    Session._identity_lookup = _identity_lookup  # type: ignore[method-assign]


def _install_flush_window() -> None:
    """Open a flush window around ``Session._flush``: the mapper events record
    in it which rows the flush may write (:func:`check_tenant_reach`). The
    instances it inserted are stamped when the flush SUCCEEDED: one that fails
    (and rolls back) stamps nothing. A stamp lasts while the row can exist: the
    session remembers the instances of its open root transaction
    per transaction (:data:`_pending_inserts`) until the root commits."""
    global _original_flush
    if _original_flush is not None:
        return
    original = Session._flush
    _original_flush = original

    def _flush(self: Session, objects: Any = None) -> None:
        window = _FlushWindow()
        token = _flush_window.set(window)
        try:
            original(self, objects)
        finally:
            _flush_window.reset(token)
        if window.inserted:
            owner = _innermost_transaction(self)
            if owner is not None:
                # no open transaction (it cannot happen after a flush): no stamp
                _pending_inserts.setdefault(owner, {}).update(window.inserted)
                for state, tenant in window.inserted.items():
                    state.info[_STAMP] = tenant

    _flush.__doc__ = original.__doc__
    Session._flush = _flush  # type: ignore[method-assign]


_original_legacy_bulk: dict[str, Any] = {}


def _tenant_mapper_names(mappers: Iterable[Mapper[Any]]) -> list[str]:
    """Class names among ``mappers`` (and their subclasses) that map a
    TenantScoped model or a table NAMED like one, sorted."""
    tenant_names = _tenant_names()
    names: set[str] = set()
    for root in mappers:
        for mapper in root.self_and_descendants:
            if _is_tenant_class(mapper.class_) or not tenant_names.isdisjoint(
                _mapper_table_names(mapper)
            ):
                names.add(mapper.class_.__name__)
    return sorted(names)


def _refuse_legacy_bulk(api: str, mappers: Iterable[Mapper[Any]]) -> None:
    """Refuse a legacy ``Session.bulk_*`` call that reaches a TenantScoped
    model, outside ``unscoped()``."""
    if bypass_active():
        return
    names = _tenant_mapper_names(mappers)
    if names:
        raise UnsafeTenantOperationError(
            f"Session.{api} on TenantScoped model {', '.join(names)} writes rows "
            "without the tenant guard (it fires neither the ORM execute nor the "
            "flush hook, so it can rewrite or plant another tenant's rows); use "
            "ORM instances (session.add) so tenant ownership is enforced, or "
            "explicit unscoped() for trusted system imports"
        )


def _mapper_of(target: Any) -> Mapper[Any] | None:
    """The mapper of a class, mapper or mapped instance (``None``: unmapped,
    which SQLAlchemy's own call then refuses)."""
    inspected = inspect(target, raiseerr=False)
    return inspected.mapper if inspected is not None else None


def _install_legacy_bulk_guard() -> None:
    """Refuse ``Session.bulk_save_objects`` / ``bulk_insert_mappings`` /
    ``bulk_update_mappings`` on TenantScoped models outside ``unscoped()``.

    The legacy bulk APIs emit their INSERT/UPDATE straight from the persistence
    layer: ``do_orm_execute`` never runs (no statement is executed through
    ``Session.execute``) and neither does ``before_flush`` (nothing is flushed),
    so no loader criterion and no ``tenant_id`` ownership check reaches them. A
    bulk update by primary key rewrites another tenant's row; a bulk insert
    plants one with any ``tenant_id``. Like ``Session.get`` above, they are
    wrapped; the refusal needs no bound tenant (there is no scoped form of them).
    """
    if _original_legacy_bulk:
        return

    def bulk_save_objects(
        self: Session, objects: Iterable[object], *args: Any, **kwargs: Any
    ) -> None:
        batch = list(objects)  # inspected here, consumed by the original below
        mappers = (_mapper_of(obj) for obj in batch)
        _refuse_legacy_bulk(
            "bulk_save_objects", [mapper for mapper in mappers if mapper is not None]
        )
        _original_legacy_bulk["bulk_save_objects"](self, batch, *args, **kwargs)

    def bulk_insert_mappings(
        self: Session, mapper: Any, mappings: Any, *args: Any, **kwargs: Any
    ) -> None:
        resolved = _mapper_of(mapper)
        _refuse_legacy_bulk(
            "bulk_insert_mappings", [resolved] if resolved is not None else []
        )
        _original_legacy_bulk["bulk_insert_mappings"](
            self, mapper, mappings, *args, **kwargs
        )

    def bulk_update_mappings(
        self: Session, mapper: Any, mappings: Any, *args: Any, **kwargs: Any
    ) -> None:
        resolved = _mapper_of(mapper)
        _refuse_legacy_bulk(
            "bulk_update_mappings", [resolved] if resolved is not None else []
        )
        _original_legacy_bulk["bulk_update_mappings"](
            self, mapper, mappings, *args, **kwargs
        )

    _original_legacy_bulk.update(
        bulk_save_objects=Session.bulk_save_objects,
        bulk_insert_mappings=Session.bulk_insert_mappings,
        bulk_update_mappings=Session.bulk_update_mappings,
    )
    bulk_save_objects.__doc__ = Session.bulk_save_objects.__doc__
    bulk_insert_mappings.__doc__ = Session.bulk_insert_mappings.__doc__
    bulk_update_mappings.__doc__ = Session.bulk_update_mappings.__doc__
    Session.bulk_save_objects = bulk_save_objects  # type: ignore[method-assign]
    Session.bulk_insert_mappings = bulk_insert_mappings  # type: ignore[method-assign]
    Session.bulk_update_mappings = bulk_update_mappings  # type: ignore[method-assign]


_guard_installed = False


def _params_override_key(parameters: Any, key: str) -> bool:
    """The caller's execution parameters supply ``key`` directly."""
    if not parameters:
        return False
    rows = parameters if isinstance(parameters, (list, tuple)) else (parameters,)
    return any(isinstance(row, Mapping) and key in row for row in rows)


def _params_override_tenant(parameters: Any) -> bool:
    """The caller's parameters name the guard's tenant bind: SQLAlchemy lets a
    passed parameter win over the bind's callable, so it would pick the tenant."""
    if not parameters:
        return False
    rows = parameters if isinstance(parameters, (list, tuple)) else (parameters,)
    return any(
        isinstance(row, (dict, Mapping))
        and any(str(key).startswith(TENANT_CRITERIA_PARAM) for key in row)
        for row in rows
    )


def _verify_column_load(state: Any) -> None:
    """A column load / refresh of a TenantScoped instance carries no criterion
    (it is keyed on the primary key of an instance already loaded), so the
    instance must be one whose ``tenant_id`` was read from the database (the
    stamp), and the bound tenant's. A forged detached instance, a
    ``merge(load=False)`` result or an unpickled one has no stamp. A row the
    RUNNING flush inserts is not stamped yet (that waits for the flush to
    succeed): its verified tenant stands in for the stamp, so a refresh of
    server-side defaults right after the INSERT is admitted."""
    refreshed = state.load_options._refresh_state
    if refreshed is None or not issubclass(refreshed.class_, TenantScoped):
        return
    stamp = refreshed.info.get(_STAMP)
    if stamp is None:
        window = _flush_window.get()
        stamp = window.inserted.get(refreshed) if window is not None else None
    tid = _bound_tenant()
    if tid is None:
        raise _missing_tenant(
            f"a column load or refresh of {refreshed.class_.__name__}",
            refreshed.class_.__name__,
        )
    if stamp is None or not _is_bound_tenant(stamp, tid):
        raise UnsafeTenantOperationError(
            f"a column load or refresh of {refreshed.class_.__name__} whose tenant_id "
            "was not read from the database under the bound tenant (a forged, "
            "merged-without-load or other tenant's instance); load it through a "
            "scoped query, or use explicit unscoped() for trusted system access"
        )
    _approve(state.statement, _TRUSTED)


def _stamp_loaded(state: Any, context: Any) -> None:
    # ``merge(load=False)`` fires ``load`` with no context: nothing was read
    if context is not None:
        raw = state.dict.get("tenant_id")
        state.info[_STAMP] = _plain_uuid(raw) if isinstance(raw, uuid.UUID) else raw


# planner_safety.py recognizes this listener by __module__ and __qualname__.
_stamp_loaded.__module__ = "sandloom.core.tenant"


def _stamp_refreshed(state: Any, context: Any, attrs: Any) -> None:
    if context is not None and (attrs is None or "tenant_id" in attrs):
        raw = state.dict.get("tenant_id")
        state.info[_STAMP] = _plain_uuid(raw) if isinstance(raw, uuid.UUID) else raw


# planner_safety.py recognizes this listener by __module__ and __qualname__.
_stamp_refreshed.__module__ = "sandloom.core.tenant"


def _verified_flush_row(operation: str) -> Any:
    """The mapper event that re-verifies every row of a flush, whatever
    ``before_flush`` listener ran before it (a late one can add or alter rows
    after the guard's own check): a TenantScoped row must carry the bound tenant,
    an UPDATE / DELETE only a row whose ``tenant_id`` was read from the database
    (a forged identity would otherwise write another tenant's row by primary
    key). It also fills the flush window with what the flush may write: the
    tables of a verified INSERT, the ``(table, primary key)`` of a verified UPDATE
    / DELETE (:func:`_flush_write_admitted`). An inserted row is stamped only
    when the whole flush succeeded (the ``Session._flush`` wrapper)."""

    def handler(mapper: Mapper[Any], _connection: Any, state: Any) -> None:
        names = _tenant_names()
        if not names or bypass_active():
            return
        table_names = _mapper_table_names(mapper)
        if not issubclass(mapper.class_, TenantScoped):
            if not names.isdisjoint(table_names):
                raise UnsafeTenantOperationError(
                    f"{mapper.class_.__name__} is not TenantScoped but maps a table "
                    "named like a TenantScoped one; a flush cannot tenant-scope its "
                    "rows. Map the model with TenantScoped, or flush inside "
                    "explicit unscoped() for trusted system access"
                )
            return
        tid = _plain_uuid(current_tenant_id())
        instance = state.obj()
        if operation == "insert" and instance.tenant_id is None:
            instance.tenant_id = tid
        if not _adopt_bound_tenant(instance, tid):
            raise TenantMismatchError(
                f"{mapper.class_.__name__}.tenant_id does not match the bound tenant"
            )
        if operation != "insert" and not _is_bound_tenant(state.info.get(_STAMP), tid):
            raise UnsafeTenantOperationError(
                f"{operation.upper()} of a {mapper.class_.__name__} whose tenant_id "
                "was not read from the database under the bound tenant (a forged or "
                "merged-without-load instance writes by primary key, so another "
                "tenant's row could be rewritten); load it through a scoped query"
            )
        window = _flush_window.get()
        if window is None:
            return
        if operation == "insert":
            window.tables.update(
                table for table in mapper.tables if isinstance(table, Table)
            )
            window.inserted[state] = tid
        else:
            # the committed primary key a WHERE pins, per table in its own key order
            window.rows.update(_row_keys(mapper, state.key[1]))

    return handler


def _record_inserted_row(mapper: Mapper[Any], _connection: Any, state: Any) -> None:
    """``after_insert``: the primary key of a row the flush just inserted joins
    the window, so a later statement of the same flush (a ``post_update``
    UPDATE) may pin it. Only a row ``before_insert`` verified is recorded."""
    window = _flush_window.get()
    if window is None or state not in window.inserted:
        return
    window.rows.update(_row_keys(mapper, mapper.primary_key_from_instance(state.obj())))


def _innermost_transaction(session: Session) -> SessionTransaction | None:
    """The savepoint the session is in, else its root transaction (``None``: no
    transaction is open). This is the owner of a flush's insert records."""
    return session.get_nested_transaction() or session.get_transaction()


def _release_inserted_rows(session: Session) -> None:
    """``after_commit``: a SAVEPOINT was released or the ROOT transaction
    committed (the event fires for both, while the committing transaction is
    still the innermost one). A released savepoint hands its insert records to
    its parent: the rows exist only if the parent commits. The root's commit
    makes its rows permanent, so their stamps stay and the records are dropped."""
    committing = _innermost_transaction(session)
    if committing is None:
        return
    records = _pending_inserts.pop(committing, None)
    parent = committing.parent
    if records and committing.nested and parent is not None:
        _pending_inserts.setdefault(parent, {}).update(records)


def _discard_insert_records(transaction: SessionTransaction) -> None:
    """Drop the insert records of ``transaction`` and the stamps they made. A
    record clears a stamp only while it still names the tenant the record made."""
    for state, tenant in _pending_inserts.pop(transaction, {}).items():
        if state.info.get(_STAMP) == tenant:
            state.info.pop(_STAMP, None)


def _forget_uncommitted_inserts(session: Session, transaction: Any) -> None:
    """``after_transaction_end``: a transaction (root, savepoint or the flush's
    own) ended. A record it still owns was never committed: a rollback undid the
    row, and ``session.close()`` rolls back an open root AND an open savepoint
    WITHOUT ``after_soft_rollback``. A stamp that outlived the row would let the
    held instance (``make_transient_to_detached``, or re-attached after another
    tenant took its primary key) write or read that tenant's row."""
    _discard_insert_records(transaction)


# planner_safety.py recognizes this listener by __module__ and __qualname__.
_forget_uncommitted_inserts.__module__ = "sandloom.core.tenant"


def _forget_rolled_back_inserts(session: Session) -> None:
    """``after_rollback``: the database transaction of the innermost boundary (a
    savepoint, else the root) was rolled back. A FAILED flush does this while
    SQLAlchemy ends only the flush's own subtransaction: the boundary stays open
    (inactive) and ``after_transaction_end`` does not name it, yet the rows it
    inserted earlier are gone. Their records and stamps go now, fail-closed; the
    records of the transactions that enclose a rolled-back savepoint stay."""
    boundary = _innermost_transaction(session)
    if boundary is not None:
        _discard_insert_records(boundary)


# planner_safety.py recognizes this listener by __module__ and __qualname__.
_forget_rolled_back_inserts.__module__ = "sandloom.core.tenant"


def install_tenant_guard() -> None:  # noqa: C901
    """Install the automatic tenant-criteria ORM hook (idempotent).

    Registered once at import; also exposed so a composition root can ensure it.
    Tenant-scoped ORM operations fail closed unless a tenant is bound or the
    caller explicitly enters ``unscoped()``.
    """
    global _guard_installed
    if _guard_installed:
        return
    criteria = _build_tenant_criteria()
    _model._tenant_criteria = criteria

    def _apply_tenant_criteria(state: Any) -> None:  # pragma: no cover - DB-exercised  # noqa: C901
        if bypass_active():
            return
        if not _tenant_tables():
            # Early exit (hot path): no TenantScoped model is mapped in this
            # process, so no statement can reach a tenant-owned table and there
            # is nothing to scope or refuse — skip the mapper scan, the cache-key
            # generation and the loader criteria entirely. Defining a
            # TenantScoped subclass invalidates the memoized table set.
            return
        if _params_override_tenant(state.parameters):
            raise UnsafeTenantOperationError(
                f"the execution parameters name {TENANT_CRITERIA_PARAM!r}, the "
                "guard's own tenant bind: a caller-supplied value would pick the "
                "tenant. Pass only your statement's own parameters"
            )
        # Column loads (deferred/expired attribute refresh of an already-loaded
        # row, by primary key) carry no criterion: they are admitted for an
        # instance whose tenant_id was read from the database (its stamp), not
        # for a forged one. Relationship loads are NOT exempt: a selectinload/
        # lazy load of a TenantScoped collection is its own query and must be
        # scoped too.
        if state.is_column_load:
            _verify_column_load(state)
            return
        scoped_param = _scoped_text_param(state.statement)
        if scoped_param is not None:
            if _params_override_key(state.parameters, scoped_param):
                raise UnsafeTenantOperationError(
                    f"the execution parameters name {scoped_param!r}, the bound "
                    "tenant parameter of scoped_text(): a caller-supplied value "
                    "would pick the tenant. Pass only your statement's own parameters"
                )
            _approve(state.statement, _SCOPED_TEXT_APPROVAL)
            return
        tenant_mappers = [
            mapper
            for mapper in state.all_mappers
            if isinstance(mapper.class_, type)
            and issubclass(mapper.class_, TenantScoped)
        ]
        # The four statement kinds ORM compiles (and the loader criteria below
        # reach). Anything else that is not ``text()`` still carries SQL: a bare
        # ``func.f(select(...))`` sets none of the four flags.
        scopable = (
            state.is_select or state.is_update or state.is_delete or state.is_insert
        )
        is_text = isinstance(state.statement, TextClause)
        cache_info: tuple[bool, Any] | None = None
        if scopable or not is_text:
            cache_info = _verdict_key(state.statement)
            if _unsafe_core_reference(state.statement, _cache_info=cache_info):
                if not state.is_insert and _current_tenant.get() is None:
                    raise _missing_tenant(
                        "a Core statement", _model_names(tenant_mappers)
                    )
                raise UnsafeTenantOperationError(
                    "Core statements on TenantScoped tables cannot be automatically "
                    "scoped; use the ORM entity or explicit unscoped() for trusted "
                    "system access"
                )
        if state.is_insert and tenant_mappers:
            raise UnsafeTenantOperationError(
                "bulk INSERT of TenantScoped models is forbidden; use ORM "
                "instances so tenant ownership is enforced, or explicit "
                "unscoped() for trusted system imports"
            )
        if not scopable:
            # A function, DDL or other executable: ORM compiles no select for
            # it, so the loader criteria below never reach a subquery it holds.
            # Whatever TenantScoped table it reaches cannot be scoped. Raw
            # ``text()`` is the caller's responsibility (``scoped()`` /
            # ``tenant_filter()``, the ``unsafe-tenant-sql`` check).
            if is_text:
                _approve(state.statement, _TRUSTED)  # the caller's own SQL
            elif _references_tenant_scoped(state.statement, _cache_info=cache_info):
                if _current_tenant.get() is None:
                    raise _missing_tenant(
                        "a " + type(state.statement).__name__ + " statement",
                        _model_names(tenant_mappers),
                    )
                raise UnsafeTenantOperationError(
                    f"a {type(state.statement).__name__} statement that reaches a "
                    "TenantScoped table cannot be automatically scoped; use an ORM "
                    "select, or explicit unscoped() for trusted system access"
                )
            return
        # Cover SELECT, INSERT *and* ORM-enabled bulk UPDATE/DELETE: a bound
        # request issuing ``update(TenantOwned).values(...)`` must not touch
        # other tenants' rows, and ``insert(Other).values(x=select(Owned.x))``
        # must not copy them. ``with_loader_criteria`` applies to the WHERE
        # clause of ORM UPDATE/DELETE and to the subqueries of an INSERT just as
        # it does to SELECT.
        if (state.is_update or state.is_delete) and tenant_mappers:
            _reject_unsafe_bulk_mutation(state)
        tid = _current_tenant.get()
        if tid is None:
            # Fail closed on ANY TenantScoped table reachable from the statement
            # — top-level entity, join target (incl. relationship joins),
            # select_from, EXISTS / IN / scalar subqueries, eager-load options
            # — not only top-level entities.
            if tenant_mappers or _references_tenant_scoped(
                state.statement, _cache_info=cache_info
            ):
                raise _missing_tenant(
                    "an ORM " + _statement_kind(state), _model_names(tenant_mappers)
                )
            return
        if not tenant_mappers and not _references_tenant_scoped(
            state.statement, _cache_info=cache_info
        ):
            # Bound tenant, but the statement provably touches no TenantScoped
            # table (memoized structural verdict — the same walk that decides
            # fail-closed above): the loader criteria would be a no-op, so do
            # not pay for building it and re-keying the statement. A later
            # lazy/selectin load of a tenant-owned relationship is its own
            # ORM execution and is scoped there.
            return
        if any(_mapper_sql_reaches_raw_tenant(mapper) for mapper in state.all_mappers):
            raise UnsafeTenantOperationError(
                "the SQL a mapper adds on its own (a column_property / deferred / "
                "query_expression expression, a relationship secondary) reads a "
                "TenantScoped table as raw Core, which the guard's criterion does "
                "not scope; read it through the ORM entity, or use explicit "
                "unscoped() for trusted system access"
            )
        # Shared structure; the VALUE is read from the context per execution.
        state.statement = state.statement.options(criteria)
        _approve(state.statement, _CRITERION)

    # planner_safety.py recognizes the guard listener by module and qualname.
    _apply_tenant_criteria.__module__ = "sandloom.core.tenant"
    event.listen(Session, "do_orm_execute", _apply_tenant_criteria)

    @event.listens_for(Session, "before_flush")
    def _enforce_tenant_writes(
        session: Session, _flush_context: Any, _instances: Any
    ) -> None:  # pragma: no cover - DB-exercised
        if bypass_active():
            return
        new, dirty = session.new, session.dirty
        tenant_objects = (
            obj
            for collection in (new, dirty, session.deleted)
            for obj in collection
            if isinstance(obj, TenantScoped)
        )
        for obj in tenant_objects:
            tid = _plain_uuid(current_tenant_id())
            object_tid = getattr(obj, "tenant_id", None)
            if obj in session.new and object_tid is None:
                obj.tenant_id = tid
            elif not _adopt_bound_tenant(obj, tid):
                raise TenantMismatchError(
                    f"{type(obj).__name__}.tenant_id does not match the bound tenant"
                )

    # The stamp: which instances had their tenant_id READ from the database.
    event.listen(TenantScoped, "load", _stamp_loaded, propagate=True, raw=True)
    event.listen(TenantScoped, "refresh", _stamp_refreshed, propagate=True, raw=True)
    # An insert's stamp waits for its flush to succeed (the ``_flush`` wrapper)
    # and goes with any end of the transaction that inserted the row that is no
    # commit of the root (per-transaction records: ``_pending_inserts``).
    event.listen(Session, "after_commit", _release_inserted_rows)
    event.listen(Session, "after_transaction_end", _forget_uncommitted_inserts)
    event.listen(Session, "after_rollback", _forget_rolled_back_inserts)
    # Per-row re-verification inside the flush (every mapper: a non-TenantScoped
    # one over a tenant table is refused here), after any later before_flush.
    for operation in ("insert", "update", "delete"):
        event.listen(
            Mapper, f"before_{operation}", _verified_flush_row(operation), raw=True
        )
    event.listen(Mapper, "after_insert", _record_inserted_row, raw=True)
    _install_identity_map_guard()
    _install_flush_window()
    _install_legacy_bulk_guard()
    _guard_installed = True
