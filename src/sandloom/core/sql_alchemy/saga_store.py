"""Relational statements of the saga runtime (ADR-0008 §2, §5, §6).

The saga runtime (:mod:`sandloom.core.sagas`) never builds SQL itself: every
statement it runs against ``saga_instances`` / ``saga_steps`` lives here.

Per step the protocol costs four statements in the transition's own UoW:
:func:`lock_instance` (``FOR UPDATE SKIP LOCKED``), :func:`upsert_step`,
:func:`update_instance` and the outbox insert of the next nudge (not here —
``publish_event``). The start adds one :func:`insert_instance` to the caller's
transaction. The timer sweep runs :func:`claim_due` (``FOR UPDATE SKIP
LOCKED LIMIT n`` + the ``swept_at`` stamp).

A database without ``skip_locked`` (:func:`skips_locked_rows`) claims each due
instance by compare-and-set on ``swept_at`` instead (:func:`stamp_due`, which
waits for a running transition rather than skipping it), and a transition
takes the instance row lock waiting.
"""

from __future__ import annotations

import enum
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, fields
from datetime import datetime
from typing import Any, Final, Literal, cast

from sqlalchemy import (
    Select,
    Table,
    and_,
    bindparam,
    delete,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from sandloom.core.sql_alchemy.models.saga import (
    ACTIVE_STATUSES,
    SagaInstance,
    SagaStepRecord,
)
from sandloom.core.sql_alchemy.portable import (
    conflict_insert,
    dialect_name,
    for_update_for,
    skips_locked_rows,
    sql_dialect,
)

INSTANCES = cast(Table, SagaInstance.__table__)
STEPS = cast(Table, SagaStepRecord.__table__)

#: Terminal statuses the retention purge removes (``parked`` never).
PURGEABLE_STATUSES = ("completed", "compensated")

#: Exceptions caught on best-effort lease release.
LEASE_RELEASE_ERRORS: Final[tuple[type[BaseException], ...]] = (
    SQLAlchemyError,
    OSError,
    RuntimeError,
    TimeoutError,
)


class _Tenants(enum.Enum):
    ANY = "any"


#: The ``tenant`` of a cross-tenant read: only the system channel (the
#: sweep, operator commands, the test harness) passes it.
ANY_TENANT: Final = _Tenants.ANY
#: Whose instance a read may return: the bound tenant (``None``: only a
#: tenant-less saga) or :data:`ANY_TENANT`. The runtime never relies on RLS
#: alone: a database without ``tenant_rls`` gets the same isolation here
#: (G-SAGA-03).
TenantFilter = uuid.UUID | None | Literal[_Tenants.ANY]


def _of_tenant(tenant: TenantFilter) -> list[Any]:
    if tenant is ANY_TENANT:
        return []
    if tenant is None:
        return [INSTANCES.c.tenant_id.is_(None)]
    return [INSTANCES.c.tenant_id == tenant]


@dataclass(slots=True)
class InstanceRow:
    """A ``saga_instances`` row as plain, mutable data (one transition)."""

    id: uuid.UUID
    saga_type: str
    definition_version: int
    saga_id: str
    tenant_id: uuid.UUID | None
    status: str
    step_index: int
    direction: str
    resolving: bool
    attempt: int
    last_outcome: str | None
    step_first_attempt_at: datetime | None
    next_attempt_at: datetime
    deadline_at: datetime
    step_deadline_at: datetime | None
    compensation_deadline_at: datetime | None
    input: dict[str, Any]
    results: dict[str, Any]
    applied: list[str]
    last_error: dict[str, Any] | None
    park_reason: str | None
    parked_from: str | None
    version: int
    trace_id: str | None
    started_by: str | None
    swept_at: datetime | None
    created_at: datetime
    updated_at: datetime
    claimed_until: datetime | None = None
    claim_token: uuid.UUID | None = None

    @classmethod
    def from_mapping(cls, row: Mapping[Any, Any]) -> InstanceRow:
        values = {f.name: row[f.name] for f in fields(cls)}
        values["results"] = dict(values["results"] or {})
        values["applied"] = list(values["applied"] or [])
        values["input"] = dict(values["input"] or {})
        return cls(**values)

    def as_values(self) -> dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}


@dataclass(frozen=True, slots=True)
class DueInstance:
    """What the sweep needs to nudge one instance."""

    id: uuid.UUID
    saga_type: str
    tenant_id: uuid.UUID | None
    version: int


#: Statements the per-step protocol runs, built once and executed with
#: parameters: building one per call (``.values(**row)`` makes one bind per
#: column, then the cache key walks them all) cost more than the database
#: round trip's own Python. A statement that depends on the database (the
#: ``ON CONFLICT`` form, ``FOR UPDATE``) is keyed by the dialect name too, so
#: it is rendered by that database's renderer. The SQL sent is unchanged.
_PREBUILT: dict[tuple[Any, ...], Any] = {}

#: Bind name of a column's value (a bind may not be named like its column).
_BIND_PREFIX = "v_"


def _prebuilt(
    session: AsyncSession, kind: tuple[Any, ...], build: Callable[[], Any]
) -> Any:
    """The statement ``build()`` makes for ``kind`` on ``session``'s dialect,
    built on the first call. A database without the renderer's form refuses in
    ``build`` every time (nothing is cached for it)."""
    name = dialect_name(session)
    renderer = sql_dialect(name)
    # The renderer's identity is part of the key (never its hash: a renderer
    # may define ``__eq__`` without ``__hash__``): one registered again (a
    # test's renderer without ``skip_locked``, a driver loaded later) is asked
    # again. The entry holds the renderer, so its ``id`` is not reused while
    # the entry lives; a hit still checks it is that renderer.
    key = (name, id(renderer), *kind)
    entry = _PREBUILT.get(key)
    if entry is None or entry[0] is not renderer:
        entry = _PREBUILT[key] = (renderer, build())
    return entry[1]


def _value_binds(table: Table, names: Sequence[str]) -> dict[str, Any]:
    """``{column: bind}`` for ``.values()``: one typed bind per column."""
    return {
        name: bindparam(_BIND_PREFIX + name, type_=table.c[name].type) for name in names
    }


def _value_params(values: Mapping[str, Any]) -> dict[str, Any]:
    return {_BIND_PREFIX + name: value for name, value in values.items()}


async def insert_instance(session: AsyncSession, values: Mapping[str, Any]) -> bool:
    """INSERT the instance unless ``(saga_type, saga_id)`` exists (create-or-get).

    ``True`` when this call created it. Runs in the CALLER's transaction: the
    unique index makes a concurrent start of the same business id wait for the
    other transaction, then see its row.
    """
    stmt = _prebuilt(
        session,
        ("insert_instance", tuple(values)),
        lambda: (
            conflict_insert(INSTANCES, session=session)
            .values(_value_binds(INSTANCES, tuple(values)))
            .on_conflict_do_nothing(index_elements=["saga_type", "saga_id"])
            .returning(INSTANCES.c.id)
        ),
    )
    created = (await session.execute(stmt, _value_params(values))).first()
    return created is not None


async def find_instance(
    session: AsyncSession, saga_type: str, saga_id: str, *, tenant: TenantFilter
) -> InstanceRow | None:
    """The instance of ``(saga_type, saga_id)`` when it belongs to ``tenant``."""
    stmt = select(INSTANCES).where(
        INSTANCES.c.saga_type == saga_type,
        INSTANCES.c.saga_id == saga_id,
        *_of_tenant(tenant),
    )
    row = (await session.execute(stmt)).mappings().first()
    return InstanceRow.from_mapping(row) if row is not None else None


async def lock_instance(
    session: AsyncSession,
    instance_id: uuid.UUID,
    *,
    tenant: TenantFilter,
    skip_locked: bool = True,
) -> InstanceRow | None:
    """Lock the instance row for one transition.

    ``skip_locked`` (the advance path): another worker holding the row means
    it owns this transition — ``None``, and the nudge is acknowledged as a
    no-op. Operator commands wait instead (bounded by the session's
    ``lock_timeout``), and so does every transition on a database without
    ``skip_locked``. An instance of another ``tenant`` is ``None`` too.
    """
    # The tenant filter is part of the statement's shape (none / ``IS NULL`` /
    # ``= :b_tenant``); the instance id and the tenant are bound per call.
    shape = "any" if tenant is ANY_TENANT else "none" if tenant is None else "tenant"

    def build() -> Select[Any]:
        where = [INSTANCES.c.id == bindparam("b_id", type_=INSTANCES.c.id.type)]
        if shape == "none":
            where.append(INSTANCES.c.tenant_id.is_(None))
        elif shape == "tenant":
            where.append(
                INSTANCES.c.tenant_id
                == bindparam("b_tenant", type_=INSTANCES.c.tenant_id.type)
            )
        return for_update_for(
            session, select(INSTANCES).where(*where), skip_locked=skip_locked
        )

    stmt = _prebuilt(session, ("lock_instance", shape, skip_locked), build)
    params: dict[str, Any] = {"b_id": instance_id}
    if shape == "tenant":
        params["b_tenant"] = tenant
    row = (await session.execute(stmt, params)).mappings().first()
    return InstanceRow.from_mapping(row) if row is not None else None


_UPDATE_FIELDS: Final = tuple(f.name for f in fields(InstanceRow) if f.name != "id")
#: ``UPDATE saga_instances SET <every column but id> WHERE id = :b_id``.
_UPDATE_INSTANCE: Final = (
    update(INSTANCES)
    .where(INSTANCES.c.id == bindparam("b_id", type_=INSTANCES.c.id.type))
    .values(_value_binds(INSTANCES, _UPDATE_FIELDS))
)


async def update_instance(session: AsyncSession, row: InstanceRow) -> None:
    """Write the (locked) row back; the caller already bumped ``version``."""
    params = {_BIND_PREFIX + name: getattr(row, name) for name in _UPDATE_FIELDS}
    params["b_id"] = row.id
    await session.execute(_UPDATE_INSTANCE, params)


_CLAIM_LEASE: Final = (
    update(INSTANCES)
    .where(
        INSTANCES.c.id == bindparam("b_id", type_=INSTANCES.c.id.type),
        INSTANCES.c.version == bindparam("b_version", type_=INSTANCES.c.version.type),
        or_(
            INSTANCES.c.claimed_until.is_(None),
            INSTANCES.c.claimed_until
            <= bindparam("b_now", type_=INSTANCES.c.claimed_until.type),
        ),
    )
    .values(
        claimed_until=bindparam("b_until", type_=INSTANCES.c.claimed_until.type),
        claim_token=bindparam("b_token", type_=INSTANCES.c.claim_token.type),
    )
)


async def claim_instance_lease(
    session: AsyncSession,
    instance_id: uuid.UUID,
    *,
    expected_version: int,
    claim_token: uuid.UUID,
    claimed_until: datetime,
    now: datetime,
) -> bool:
    """Claim ``instance_id`` if unleased or its previous lease expired.

    ``True`` when this worker now owns the lease until ``claimed_until`` with
    ``claim_token`` (caller commits before doing step I/O).
    """
    result = await session.execute(
        _CLAIM_LEASE,
        {
            "b_id": instance_id,
            "b_version": expected_version,
            "b_now": now,
            "b_until": claimed_until,
            "b_token": claim_token,
        },
    )
    return int(getattr(result, "rowcount", 0) or 0) == 1


_RELEASE_LEASE: Final = (
    update(INSTANCES)
    .where(
        INSTANCES.c.id == bindparam("b_id", type_=INSTANCES.c.id.type),
        INSTANCES.c.claim_token
        == bindparam("b_token", type_=INSTANCES.c.claim_token.type),
    )
    .values(claimed_until=None, claim_token=None)
)


async def release_instance_lease(
    session: AsyncSession,
    instance_id: uuid.UUID,
    *,
    claim_token: uuid.UUID,
) -> bool:
    """Clear the lease only if ``claim_token`` still owns it."""
    result = await session.execute(
        _RELEASE_LEASE,
        {"b_id": instance_id, "b_token": claim_token},
    )
    return int(getattr(result, "rowcount", 0) or 0) == 1


_UPDATE_INSTANCE_IF_CLAIMED: Final = (
    update(INSTANCES)
    .where(
        INSTANCES.c.id == bindparam("b_id", type_=INSTANCES.c.id.type),
        INSTANCES.c.version
        == bindparam("b_expected_version", type_=INSTANCES.c.version.type),
        INSTANCES.c.claim_token
        == bindparam("b_claim_token", type_=INSTANCES.c.claim_token.type),
    )
    .values(_value_binds(INSTANCES, _UPDATE_FIELDS))
)


async def update_instance_if_claimed(
    session: AsyncSession,
    row: InstanceRow,
    *,
    expected_version: int,
    claim_token: uuid.UUID,
) -> bool:
    """CAS-write ``row`` only if ``(id, expected_version, claim_token)`` match.

    Caller clears ``row.claimed_until`` / ``row.claim_token`` and bumps
    ``row.version`` before calling.
    """
    params = {_BIND_PREFIX + name: getattr(row, name) for name in _UPDATE_FIELDS}
    params["b_id"] = row.id
    params["b_expected_version"] = expected_version
    params["b_claim_token"] = claim_token
    result = await session.execute(_UPDATE_INSTANCE_IF_CLAIMED, params)
    return int(getattr(result, "rowcount", 0) or 0) == 1


async def upsert_step(session: AsyncSession, values: Mapping[str, Any]) -> None:
    """Insert or update the ``(instance, step, direction)`` row in place.

    ``first_attempt_at`` keeps its first value; ``attempts`` is the caller's
    running count (the instance row is locked, so no concurrent writer).
    """

    def build() -> Any:
        stmt = conflict_insert(STEPS, session=session).values(
            _value_binds(STEPS, tuple(values))
        )
        updated: dict[str, Any] = {
            key: stmt.excluded[key]
            for key in values
            if key not in ("instance_id", "step", "direction", "first_attempt_at")
        }
        updated["first_attempt_at"] = func.coalesce(
            STEPS.c.first_attempt_at, stmt.excluded.first_attempt_at
        )
        return stmt.on_conflict_do_update(
            index_elements=["instance_id", "step", "direction"], set_=updated
        )

    stmt = _prebuilt(session, ("upsert_step", tuple(values)), build)
    await session.execute(stmt, _value_params(values))


async def mark_step_started(
    session: AsyncSession, values: Mapping[str, Any]
) -> Mapping[str, Any] | None:
    """Insert the ``(instance, step, direction)`` row as ``started`` unless it
    exists (the durable "being called" marker of a forward command step).

    ``None`` when this call inserted it; otherwise the existing row's
    ``status``, ``outcome`` and ``first_attempt_at`` (a surviving marker of
    a call whose transition rolled back, or a recorded attempt)."""
    stmt = _prebuilt(
        session,
        ("mark_step_started", tuple(values)),
        lambda: (
            conflict_insert(STEPS, session=session)
            .values(_value_binds(STEPS, tuple(values)))
            .on_conflict_do_nothing(index_elements=["instance_id", "step", "direction"])
            .returning(STEPS.c.step)
        ),
    )
    inserted = await session.execute(stmt, _value_params(values))
    if inserted.first() is not None:
        return None
    found = await session.execute(
        select(STEPS.c.status, STEPS.c.outcome, STEPS.c.first_attempt_at)
        .where(STEPS.c.instance_id == values["instance_id"])
        .where(STEPS.c.step == values["step"])
        .where(STEPS.c.direction == values["direction"])
        .limit(1)
    )
    row = found.mappings().first()
    return None if row is None else dict(row)


_STEP_STARTED: Final = (
    select(STEPS.c.step)
    .where(
        STEPS.c.instance_id == bindparam("b_instance", type_=STEPS.c.instance_id.type)
    )
    .where(STEPS.c.step == bindparam("b_step", type_=STEPS.c.step.type))
    .where(STEPS.c.direction == bindparam("b_direction", type_=STEPS.c.direction.type))
    .limit(1)
)


async def step_started(
    session: AsyncSession, instance_id: uuid.UUID, step: str, direction: str
) -> bool:
    """Whether the step was ever called (a marker or a recorded attempt)."""
    found = await session.execute(
        _STEP_STARTED,
        {"b_instance": instance_id, "b_step": step, "b_direction": direction},
    )
    return found.first() is not None


def _due_clause(now: datetime, swept_before: datetime) -> Any:
    """Active instances the sweep must nudge now.

    A deadline that passed always counts. ``next_attempt_at`` counts when a
    backoff elapsed (``next_attempt_at > updated_at``) or when the instance
    has not moved for a whole interval (its own nudge was lost): an instance
    whose transition just published its next nudge (``next_attempt_at ==
    updated_at``) is left to that nudge.
    """
    retry_due = and_(
        INSTANCES.c.next_attempt_at <= now,
        or_(
            INSTANCES.c.next_attempt_at > INSTANCES.c.updated_at,
            INSTANCES.c.updated_at <= swept_before,
        ),
    )
    running = and_(
        INSTANCES.c.status == "running",
        or_(
            retry_due,
            INSTANCES.c.deadline_at <= now,
            INSTANCES.c.step_deadline_at <= now,
        ),
    )
    compensating = and_(
        INSTANCES.c.status == "compensating",
        or_(retry_due, INSTANCES.c.compensation_deadline_at <= now),
    )
    not_leased = or_(
        INSTANCES.c.claimed_until.is_(None),
        INSTANCES.c.claimed_until <= now,
    )
    return and_(or_(running, compensating), not_leased)


def claims_by_stamp(session: AsyncSession) -> bool:
    """Whether the sweep on ``session``'s database claims with
    :func:`due_candidates` + :func:`stamp_due` (no ``skip_locked``) rather
    than :func:`claim_due`."""
    return not skips_locked_rows(session)


def _not_swept(swept_before: datetime) -> Any:
    return or_(INSTANCES.c.swept_at.is_(None), INSTANCES.c.swept_at <= swept_before)


async def claim_due(
    session: AsyncSession, *, now: datetime, swept_before: datetime, limit: int
) -> list[DueInstance]:
    """The due active instances not nudged since ``swept_before``, stamped now.

    ``FOR UPDATE SKIP LOCKED``: an instance whose step is running right now is
    skipped (its own transition publishes the next nudge, or the next tick
    finds it again). Without ``skip_locked`` the sweep reads
    :func:`due_candidates` and claims each with :func:`stamp_due` in its own
    short transaction; here, in one transaction, for a single caller.
    """
    if claims_by_stamp(session):
        candidates = await due_candidates(
            session, now=now, swept_before=swept_before, limit=limit
        )
        return [
            d
            for d in candidates
            if await stamp_due(session, d, now=now, swept_before=swept_before)
        ]
    stmt = for_update_for(
        session,
        select(
            INSTANCES.c.id,
            INSTANCES.c.saga_type,
            INSTANCES.c.tenant_id,
            INSTANCES.c.version,
        )
        .where(_due_clause(now, swept_before), _not_swept(swept_before))
        .order_by(INSTANCES.c.next_attempt_at)
        .limit(limit),
        skip_locked=True,
    )
    rows = (await session.execute(stmt)).all()
    due = [DueInstance(r.id, r.saga_type, r.tenant_id, r.version) for r in rows]
    if due:
        await session.execute(
            update(INSTANCES)
            .where(INSTANCES.c.id.in_([d.id for d in due]))
            .values(swept_at=now)
        )
    return due


async def due_candidates(
    session: AsyncSession, *, now: datetime, swept_before: datetime, limit: int
) -> list[DueInstance]:
    """The due instances :func:`claim_due` would take, read without a lock
    (the sweep without ``skip_locked``; each is then claimed by
    :func:`stamp_due`)."""
    rows = (
        await session.execute(
            select(
                INSTANCES.c.id,
                INSTANCES.c.saga_type,
                INSTANCES.c.tenant_id,
                INSTANCES.c.version,
            )
            .where(_due_clause(now, swept_before), _not_swept(swept_before))
            .order_by(INSTANCES.c.next_attempt_at)
            .limit(limit)
        )
    ).all()
    return [DueInstance(r.id, r.saga_type, r.tenant_id, r.version) for r in rows]


async def stamp_due(
    session: AsyncSession,
    instance: DueInstance,
    *,
    now: datetime,
    swept_before: datetime,
) -> bool:
    """Claim one :func:`due_candidates` instance by compare-and-set on
    ``swept_at``; ``True`` when this call stamped it.

    The ``UPDATE`` re-checks the read: still unswept, still due and still at
    the version read (a transition that committed meanwhile publishes its own
    nudge). Two sweeps racing for it both run the ``UPDATE``; the database
    applies one, and the other's re-checked condition no longer matches. On a
    database with row locks it WAITS for a transition holding the instance
    rather than skipping it, so the sweep runs it in its own short
    transaction.
    """
    stamped = await session.execute(
        update(INSTANCES)
        .where(
            INSTANCES.c.id == instance.id,
            INSTANCES.c.version == instance.version,
            _due_clause(now, swept_before),
            _not_swept(swept_before),
        )
        .values(swept_at=now)
    )
    return int(getattr(stamped, "rowcount", 0) or 0) == 1


async def count_by_status(session: AsyncSession) -> list[tuple[str, str, int]]:
    """``(saga_type, status, count)`` — the ``sandloom_saga_instances`` gauge."""
    stmt = select(INSTANCES.c.saga_type, INSTANCES.c.status, func.count()).group_by(
        INSTANCES.c.saga_type, INSTANCES.c.status
    )
    return [(str(t), str(s), int(n)) for t, s, n in (await session.execute(stmt)).all()]


async def attention_counts(session: AsyncSession, now: datetime) -> dict[str, int]:
    """Parked and overdue (active past their deadline) instances
    (``sandloom doctor``).
    """
    parked = select(func.count()).where(INSTANCES.c.status == "parked")
    overdue = select(func.count()).where(
        INSTANCES.c.status.in_(ACTIVE_STATUSES), INSTANCES.c.deadline_at <= now
    )
    return {
        "parked": int((await session.execute(parked)).scalar_one()),
        "overdue": int((await session.execute(overdue)).scalar_one()),
    }


async def active_definitions(session: AsyncSession) -> list[tuple[str, int, int]]:
    """``(saga_type, definition_version, count)`` of the active instances."""
    stmt = (
        select(INSTANCES.c.saga_type, INSTANCES.c.definition_version, func.count())
        .where(INSTANCES.c.status.in_(ACTIVE_STATUSES))
        .group_by(INSTANCES.c.saga_type, INSTANCES.c.definition_version)
    )
    rows = (await session.execute(stmt)).all()
    return [(str(t), int(v), int(n)) for t, v, n in rows]


@dataclass(frozen=True, slots=True)
class ListFilter:
    saga_type: str | None = None
    status: Sequence[str] = ()
    version: int | None = None
    tenant_id: uuid.UUID | None = None
    created_before: datetime | None = None
    #: The actionable view: parked, compensating, or active past the deadline.
    actionable_at: datetime | None = None
    limit: int = 100


async def list_instances(session: AsyncSession, flt: ListFilter) -> list[InstanceRow]:
    stmt = select(INSTANCES)
    if flt.saga_type:
        stmt = stmt.where(INSTANCES.c.saga_type == flt.saga_type)
    if flt.status:
        stmt = stmt.where(INSTANCES.c.status.in_(list(flt.status)))
    if flt.version is not None:
        stmt = stmt.where(INSTANCES.c.definition_version == flt.version)
    if flt.tenant_id is not None:
        stmt = stmt.where(INSTANCES.c.tenant_id == flt.tenant_id)
    if flt.created_before is not None:
        stmt = stmt.where(INSTANCES.c.created_at <= flt.created_before)
    if flt.actionable_at is not None:
        stmt = stmt.where(
            or_(
                INSTANCES.c.status.in_(("parked", "compensating")),
                and_(
                    INSTANCES.c.status == "running",
                    INSTANCES.c.deadline_at <= flt.actionable_at,
                ),
            )
        )
    stmt = stmt.order_by(INSTANCES.c.created_at).limit(flt.limit)
    rows = (await session.execute(stmt)).mappings().all()
    return [InstanceRow.from_mapping(r) for r in rows]


async def steps_of(
    session: AsyncSession, instance_id: uuid.UUID
) -> list[dict[str, Any]]:
    stmt = (
        select(STEPS)
        .where(STEPS.c.instance_id == instance_id)
        .order_by(STEPS.c.first_attempt_at.nulls_last(), STEPS.c.direction)
    )
    return [dict(r) for r in (await session.execute(stmt)).mappings().all()]


async def purge_terminal(
    session: AsyncSession, *, before: datetime, limit: int = 1000
) -> int:
    """Delete up to ``limit`` completed / compensated instances (and their
    steps) last updated before ``before``. Parked instances are kept for an
    operator."""
    if limit <= 0:
        return 0
    candidates = (
        select(INSTANCES.c.id)
        .where(
            INSTANCES.c.status.in_(PURGEABLE_STATUSES),
            INSTANCES.c.updated_at < before,
        )
        .order_by(INSTANCES.c.updated_at)
        .limit(limit)
    )
    if skips_locked_rows(session):
        candidates = for_update_for(session, candidates, skip_locked=True)
    doomed_ids = list((await session.execute(candidates)).scalars())
    if not doomed_ids:
        return 0
    await session.execute(delete(STEPS).where(STEPS.c.instance_id.in_(doomed_ids)))
    result = await session.execute(
        delete(INSTANCES).where(INSTANCES.c.id.in_(doomed_ids))
    )
    return int(getattr(result, "rowcount", 0) or 0)


__all__ = [
    "ANY_TENANT",
    "INSTANCES",
    "active_definitions",
    "PURGEABLE_STATUSES",
    "STEPS",
    "DueInstance",
    "TenantFilter",
    "InstanceRow",
    "ListFilter",
    "attention_counts",
    "claim_due",
    "claim_instance_lease",
    "claims_by_stamp",
    "due_candidates",
    "release_instance_lease",
    "stamp_due",
    "count_by_status",
    "find_instance",
    "insert_instance",
    "list_instances",
    "lock_instance",
    "purge_terminal",
    "steps_of",
    "update_instance",
    "update_instance_if_claimed",
    "upsert_step",
]
