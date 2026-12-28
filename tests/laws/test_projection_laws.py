"""Projection convergence laws (spec §8.2; the model is §6.4).

Through the real L1 ``sandloom.sdk.projections.Projection`` (validation, SANDLOOM-B012)
and its apply path (kernel ``monotonic_upsert`` / ``monotonic_delete`` and the
delta upsert) on real PostgreSQL. Properties:

* **full-state convergence** (§6.4 item 3): for any interleaving of a
  projection's full-state events with duplicates, the final row equals the
  max-version event's fields per source group;
* **field ownership** (§6.4 item 2): a column owned by two groups, or both
  owned and ``insert_only``, is refused with SANDLOOM-B012; at apply time a mapper
  writing a column its group does not own is refused;
* **deltas only with the inbox** (§6.4 item 4): a delta mapper is accepted
  iff the projection's consumers are durable (refused, SANDLOOM-B012, with
  ``at_least_once=True``); applied under the durable inbox claim, any
  duplicated / shuffled delivery counts each delta exactly once;
* **tombstones beat late older upserts** (§6.4 item 5): whatever the order
  and duplication, a tombstone that is the newest event of its group hides the
  row, and no older upsert (late or redelivered) resurrects it.

"A delta mapper on any other target is SANDLOOM-B012" (``Projection(store=...)``)
is pinned in ``tests/sdk/test_sdk_projection_ops.py``.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from _hypothesis_profile import examples
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from pydantic import BaseModel, ConfigDict
from sqlalchemy import DateTime, Integer, String, Table, Uuid, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from sandloom.sdk import Event, TenantScoped
from sandloom.sdk import db as unit_db
from sandloom.sdk.data import conflict_insert
from sandloom.sdk.effects import durable_inbox
from sandloom.sdk.errors import ProjectionDefinitionError
from sandloom.sdk.events import EventEnvelope, decode
from sandloom.sdk.projections import (
    Denormalized,
    Mapper,
    Projection,
    ProjectionConsumerDescriptor,
    ProjectionView,
    SourceGroup,
    delta,
    full_state,
    make_consumer_callback,
    monotonic_update,
    monotonic_upsert,
    tombstone,
)
from sandloom.sdk.tenant import bind_tenant, unscoped
from sandloom.sdk.testing import bind_test_uow
from sandloom.sdk.testing.fixtures import *  # noqa: F403

DB_LAWS = settings(
    max_examples=examples(150),
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
PURE_LAWS = settings(max_examples=examples(200), deadline=None)

# --------------------------------------------------------------------------- #
# The read model and its events (private base: never in framework metadata)
# --------------------------------------------------------------------------- #


class _LawsBase(DeclarativeBase):
    pass


class LawsItemIndex(_LawsBase, TenantScoped):
    __tablename__ = "laws_projection_item_index"

    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    item_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    title: Mapped[str | None] = mapped_column(String(50), nullable=True)
    body: Mapped[str | None] = mapped_column(String(50), nullable=True)
    item_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    score_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tag: Mapped[str | None] = mapped_column(String(50), nullable=True)
    tag_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    likes: Mapped[int] = mapped_column(Integer, default=0)
    like_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class ItemSaved(Event, channel="lawsproj.item.saved.v1"):
    item_id: UUID
    tenant_id: UUID
    title: str
    body: str
    version: int


class ItemDeleted(Event, channel="lawsproj.item.deleted.v1"):
    item_id: UUID
    tenant_id: UUID
    version: int


class ItemScored(Event, channel="lawsproj.item.scored.v1"):
    item_id: UUID
    tenant_id: UUID
    score: int
    version: int


class ItemLiked(Event, channel="lawsproj.item.liked.v1"):
    item_id: UUID
    tenant_id: UUID
    version: int


class ItemTouched(Event, channel="lawsproj.item.touched.v1"):
    """A generic event for the definition-only properties."""

    item_id: UUID
    tenant_id: UUID
    version: int


ITEM_GROUP = SourceGroup(
    events={
        ItemSaved: full_state(lambda e: {"title": e.title, "body": e.body}),
        ItemDeleted: tombstone(lambda e: {}),
    },
    aggregate_key="item_id",
    version_field="version",
    version_column="item_version",
    owns=("title", "body"),
)
SCORE_GROUP = SourceGroup(
    events={ItemScored: full_state(lambda e: {"score": e.score})},
    aggregate_key="item_id",
    version_field="version",
    version_column="score_version",
    owns=("score",),
)
LIKES_GROUP = SourceGroup(
    events={ItemLiked: delta(lambda e: {"likes": 1})},
    aggregate_key="item_id",
    version_field="version",
    version_column="like_version",
    owns=("likes",),
)
ITEM_INDEX = Projection(
    "lawsproj.items",
    key=("tenant_id", "item_id"),
    model=LawsItemIndex,
    groups=[ITEM_GROUP, SCORE_GROUP, LIKES_GROUP],
)
GROUP_OF: dict[type[Event], SourceGroup] = {
    ItemSaved: ITEM_GROUP,
    ItemDeleted: ITEM_GROUP,
    ItemScored: SCORE_GROUP,
    ItemLiked: LIKES_GROUP,
}


class ItemRow(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    item_id: UUID
    title: str | None
    body: str | None
    score: int | None


@pytest_asyncio.fixture
async def index_db(db_uow: Any) -> AsyncIterator[Any]:
    """``db`` bound as the unit (``apply`` writes through ``db()``) with the read
    model's table (created in the rolled-back test)."""

    def create(sync: Any) -> None:
        with unscoped():  # the DDL names a tenant table: system work (ADR-0018)
            _LawsBase.metadata.create_all(
                sync.connection(), tables=[cast(Table, LawsItemIndex.__table__)]
            )

    await db_uow.run_sync(create)
    yield db_uow


async def _apply(event: Event) -> None:
    group = GROUP_OF[type(event)]
    await ITEM_INDEX.apply(group, event, group.events[type(event)])


async def _row(db: Any, tenant: UUID, item: UUID) -> LawsItemIndex | None:
    db.expire_all()
    found: LawsItemIndex | None = await db.get(LawsItemIndex, (tenant, item))
    return found


# --------------------------------------------------------------------------- #
# Strategies
# --------------------------------------------------------------------------- #

TEXT = st.text(alphabet="abcdefghij", min_size=0, max_size=8)
VERSIONS = st.sets(st.integers(min_value=1, max_value=60), min_size=1, max_size=5)


@st.composite
def aggregate_histories(draw: st.DrawFn) -> dict[str, Any]:
    """One aggregate's events: per group, one event per (unique) version."""
    item_versions = sorted(draw(VERSIONS))
    score_versions = sorted(draw(VERSIONS))
    return {
        "items": [(v, draw(TEXT), draw(TEXT)) for v in item_versions],
        "scores": [(v, draw(st.integers(-1000, 1000))) for v in score_versions],
    }


def _with_redeliveries(
    data: st.DataObject, events: list[Event], *, max_dups: int = 6
) -> list[Event]:
    """``events`` plus redeliveries of some of them, in an arbitrary order."""
    dups = data.draw(
        st.lists(st.sampled_from(events), max_size=max_dups), label="redeliveries"
    )
    return data.draw(st.permutations([*events, *dups]), label="delivery order")


# --------------------------------------------------------------------------- #
# Full-state convergence (§6.4 item 3)
# --------------------------------------------------------------------------- #


@DB_LAWS
@given(
    histories=st.lists(aggregate_histories(), min_size=1, max_size=3),
    data=st.data(),
)
async def test_full_state_converges_to_the_max_version_event_per_group(
    index_db: Any, histories: list[dict[str, Any]], data: st.DataObject
) -> None:
    tenant = uuid4()
    items = [uuid4() for _ in histories]
    events: list[Event] = []
    for item, history in zip(items, histories, strict=True):
        events += [
            ItemSaved(item_id=item, tenant_id=tenant, title=t, body=b, version=v)
            for v, t, b in history["items"]
        ]
        events += [
            ItemScored(item_id=item, tenant_id=tenant, score=s, version=v)
            for v, s in history["scores"]
        ]
    deliveries = _with_redeliveries(data, events, max_dups=8)

    with bind_tenant(tenant):
        for event in deliveries:
            await _apply(event)
        for item, history in zip(items, histories, strict=True):
            row = await _row(index_db, tenant, item)
            assert row is not None
            v_item, title, body = max(history["items"])
            v_score, score = max(history["scores"])
            assert (row.title, row.body, row.item_version) == (title, body, v_item)
            assert (row.score, row.score_version) == (score, v_score)
            assert row.deleted_at is None


# --------------------------------------------------------------------------- #
# Tombstones beat late older upserts (§6.4 item 5)
# --------------------------------------------------------------------------- #


@st.composite
def item_histories_with_tombstones(
    draw: st.DrawFn,
) -> list[tuple[int, str, str | None]]:
    """``(version, kind, title)`` with unique versions and >= 1 tombstone."""
    versions = sorted(
        draw(st.sets(st.integers(min_value=1, max_value=60), min_size=1, max_size=6))
    )
    kinds = draw(
        st.lists(
            st.sampled_from(["upsert", "tombstone"]),
            min_size=len(versions),
            max_size=len(versions),
        )
    )
    kinds[draw(st.integers(min_value=0, max_value=len(versions) - 1))] = "tombstone"
    return [
        (v, k, draw(TEXT) if k == "upsert" else None)
        for v, k in zip(versions, kinds, strict=True)
    ]


@DB_LAWS
@given(history=item_histories_with_tombstones(), data=st.data())
async def test_a_tombstone_beats_any_late_older_upsert(
    index_db: Any, history: list[tuple[int, str, str | None]], data: st.DataObject
) -> None:
    tenant, item = uuid4(), uuid4()

    def event(version: int, kind: str, title: str | None) -> Event:
        if kind == "tombstone":
            return ItemDeleted(item_id=item, tenant_id=tenant, version=version)
        assert title is not None
        return ItemSaved(
            item_id=item, tenant_id=tenant, title=title, body="", version=version
        )

    events = [event(*h) for h in history]
    deliveries = _with_redeliveries(data, events)
    newest_version, newest_kind, newest_title = max(history)
    view: ProjectionView[ItemRow] = ProjectionView(ITEM_INDEX, ItemRow, index_db)
    key = {"tenant_id": tenant, "item_id": item}

    async def check() -> None:
        row = await _row(index_db, tenant, item)
        assert row is not None and row.item_version == newest_version
        if newest_kind == "tombstone":
            assert row.deleted_at is not None
            assert await view.get(key) is None
        else:
            assert row.deleted_at is None and row.title == newest_title
            found = await view.get(key)
            assert found is not None and found.title == newest_title

    with bind_tenant(tenant):
        for e in deliveries:
            await _apply(e)
        await check()
        # every older upsert arrives (again) late: nothing changes
        for version, kind, title in history:
            if kind == "upsert" and version < newest_version:
                await _apply(event(version, kind, title))
        await check()


# --------------------------------------------------------------------------- #
# Field ownership (§6.4 item 2)
# --------------------------------------------------------------------------- #

OWNABLE = ("title", "body", "score", "tag")
VERSION_COLUMNS = ("item_version", "score_version", "tag_version")


def _touch_group(
    index: int, owns: tuple[str, ...], kind: str = "full_state"
) -> SourceGroup:
    wrap = {"full_state": full_state, "delta": delta, "tombstone": tombstone}[kind]

    def fields(event: ItemTouched) -> dict[str, Any]:
        return dict.fromkeys(owns)

    return SourceGroup(
        events={ItemTouched: wrap(fields)},
        aggregate_key="item_id",
        version_field="version",
        version_column=VERSION_COLUMNS[index],
        owns=owns,
    )


@PURE_LAWS
@given(
    owned=st.lists(
        st.sets(st.sampled_from(OWNABLE), max_size=3), min_size=1, max_size=3
    ),
    insert_only=st.sets(st.sampled_from(OWNABLE), max_size=2),
)
def test_a_column_has_exactly_one_owner_or_the_projection_is_refused(
    owned: list[set[str]], insert_only: set[str]
) -> None:
    groups = [_touch_group(i, tuple(sorted(cols))) for i, cols in enumerate(owned)]
    all_owned = [c for cols in owned for c in cols]
    disjoint = len(all_owned) == len(set(all_owned))
    valid = disjoint and not (set(all_owned) & insert_only)

    def build() -> Projection:
        return Projection(
            "lawsproj.ownership",
            key=("tenant_id", "item_id"),
            model=LawsItemIndex,
            groups=groups,
            insert_only=dict.fromkeys(insert_only, "seed"),
        )

    if valid:
        built = build()
        owners: dict[str, int] = {}
        for index, group in enumerate(built.groups):
            for column in group.owns:
                assert column not in owners
                owners[column] = index
        return
    with pytest.raises(ProjectionDefinitionError) as refused:
        build()
    assert refused.value.sandloom_code == "SANDLOOM-B012"
    assert "owned by groups" in str(refused.value) or "insert_only" in str(
        refused.value
    )


@DB_LAWS
@given(writes=st.sets(st.sampled_from(("title", "body", "score")), min_size=1))
async def test_a_mapper_writing_a_column_its_group_does_not_own_is_refused(
    index_db: Any, writes: set[str]
) -> None:
    """``ITEM_GROUP`` owns ``title`` and ``body``; its mapper writes ``writes``."""
    tenant, item = uuid4(), uuid4()
    mapper: Mapper[ItemSaved] = full_state(
        lambda e: {c: ("x" if c != "score" else 1) for c in writes}
    )
    event = ItemSaved(item_id=item, tenant_id=tenant, title="t", body="b", version=1)
    with bind_tenant(tenant):
        if writes <= set(ITEM_GROUP.owns):
            assert await ITEM_INDEX.apply(ITEM_GROUP, event, mapper)
            row = await _row(index_db, tenant, item)
            assert row is not None
            assert {c: getattr(row, c) for c in writes} == dict.fromkeys(writes, "x")
            return
        with pytest.raises(ProjectionDefinitionError, match="does not own"):
            await ITEM_INDEX.apply(ITEM_GROUP, event, mapper)
        assert await _row(index_db, tenant, item) is None


# --------------------------------------------------------------------------- #
# Deltas only with the durable inbox (§6.4 item 4)
# --------------------------------------------------------------------------- #


@PURE_LAWS
@given(
    kinds=st.lists(
        st.sampled_from(["full_state", "delta", "tombstone"]), min_size=1, max_size=3
    ),
    at_least_once=st.booleans(),
)
def test_a_delta_mapper_is_accepted_only_under_the_durable_inbox(
    kinds: list[str], at_least_once: bool
) -> None:
    groups = [_touch_group(i, (OWNABLE[i],), kind) for i, kind in enumerate(kinds)]

    def build() -> Projection:
        return Projection(
            "lawsproj.deltas",
            key=("tenant_id", "item_id"),
            model=LawsItemIndex,
            groups=groups,
            at_least_once=at_least_once,
        )

    if "delta" in kinds and at_least_once:
        with pytest.raises(ProjectionDefinitionError, match="durable inbox") as refused:
            build()
        assert refused.value.sandloom_code == "SANDLOOM-B012"
        return
    consumers = build().consumers()
    assert len(consumers) == len(kinds)
    if "delta" in kinds:
        assert all(c.durable for c in consumers)


@DB_LAWS
@given(
    versions=st.sets(st.integers(min_value=1, max_value=60), min_size=1, max_size=6),
    data=st.data(),
)
async def test_deltas_under_the_inbox_count_each_event_exactly_once(
    index_db: Any, versions: set[int], data: st.DataObject
) -> None:
    """Each delta envelope is delivered 1..3 times in any order; the consumer
    claims the durable inbox in its own unit before applying (as a durable
    consumer does), so the count is the number of distinct events."""
    tenant, item = uuid4(), uuid4()
    consumer = next(
        c for c in ITEM_INDEX.consumers() if c.source_channel == ItemLiked.channel
    )
    assert consumer.durable
    inbox = durable_inbox(consumer.name)
    envelopes = [
        {
            "id": f"laws-like-{uuid4()}",
            "channel": ItemLiked.channel,
            "payload": {"item_id": str(item), "tenant_id": str(tenant), "version": v},
        }
        for v in sorted(versions)
    ]
    copies = data.draw(
        st.lists(
            st.integers(min_value=1, max_value=3),
            min_size=len(envelopes),
            max_size=len(envelopes),
        ),
        label="copies",
    )
    deliveries = data.draw(
        st.permutations(
            [e for e, n in zip(envelopes, copies, strict=True) for _ in range(n)]
        ),
        label="delivery order",
    )
    with bind_tenant(tenant):
        for envelope in deliveries:
            if await inbox.claim(index_db, str(envelope["id"])):
                await consumer.handler(envelope)
        row = await _row(index_db, tenant, item)
    assert row is not None
    assert (row.likes, row.like_version) == (len(versions), max(versions))


# --------------------------------------------------------------------------- #
# decode(view, envelope) + Denormalized snapshot race laws (C-PROJ-06)
# --------------------------------------------------------------------------- #


class LawsDenormSnapshot(_LawsBase, TenantScoped):
    __tablename__ = "laws_denorm_parent_snapshot"

    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    parent_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    name: Mapped[str] = mapped_column(String(50), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    version: Mapped[int | None] = mapped_column(Integer, nullable=True)


class LawsDenormChild(_LawsBase, TenantScoped):
    __tablename__ = "laws_denorm_child_index"

    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    child_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    title: Mapped[str] = mapped_column(String(50), nullable=False)
    child_status: Mapped[str] = mapped_column(String(32), nullable=False)
    child_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    parent_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    parent_name: Mapped[str] = mapped_column(String(50), nullable=False, default="")
    parent_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="unknown"
    )
    parent_version: Mapped[int | None] = mapped_column(Integer, nullable=True)


class DenormParentSaved(Event, channel="lawsproj.parent.saved.v1"):
    parent_id: UUID
    tenant_id: UUID
    name: str
    status: str
    version: int


class DenormChildSaved(Event, channel="lawsproj.child.saved.v1"):
    child_id: UUID
    tenant_id: UUID
    parent_id: UUID
    title: str
    status: str
    version: int


def test_decode_reads_envelope_payload_and_ignores_unknown_keys() -> None:
    tenant_id, parent_id = uuid4(), uuid4()
    envelope = cast(
        EventEnvelope,
        {
            "id": "e1",
            "channel": DenormParentSaved.channel,
            "payload": {
                "parent_id": str(parent_id),
                "tenant_id": str(tenant_id),
                "name": "Alpha",
                "status": "active",
                "version": 3,
                "unknown_future_field": {"nested": True},
            },
        },
    )
    decoded = decode(DenormParentSaved, envelope)
    assert decoded == DenormParentSaved(
        parent_id=parent_id,
        tenant_id=tenant_id,
        name="Alpha",
        status="active",
        version=3,
    )


def _committing_opener(sessionmaker: async_sessionmaker[Any]) -> Any:
    @asynccontextmanager
    async def opener(_name: str) -> AsyncIterator[Any]:
        async with sessionmaker() as session:
            try:
                with bind_test_uow(session):
                    yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    return opener


def _denorm_delivery(name: str, channel: str, handler: Any, opener: Any) -> Any:
    return make_consumer_callback(
        ProjectionConsumerDescriptor(
            name=name,
            source_channel=channel,
            projection="lawsproj.denorm",
            handler=handler,
            bind_tenant_from="tenant_id",
        ),
        "default",
        opener,
    )


async def _ensure_denorm_tables(engine: AsyncEngine) -> None:
    def create(sync: Any) -> None:
        with unscoped():
            _LawsBase.metadata.create_all(
                sync,
                tables=[
                    cast(Table, LawsDenormSnapshot.__table__),
                    cast(Table, LawsDenormChild.__table__),
                ],
            )

    async with engine.begin() as conn:
        await conn.run_sync(create)


async def _hand_lock_snapshot(tenant_id: UUID, parent_id: UUID) -> Any:
    """Lock the snapshot row, inserting a NULL-version placeholder when absent."""
    session = unit_db()
    stmt = (
        select(
            LawsDenormSnapshot.name,
            LawsDenormSnapshot.status,
            LawsDenormSnapshot.version,
        )
        .where(
            LawsDenormSnapshot.tenant_id == tenant_id,
            LawsDenormSnapshot.parent_id == parent_id,
        )
        .with_for_update()
    )
    snap = (await session.execute(stmt)).first()
    if snap is not None:
        return snap
    placeholder = (
        conflict_insert(cast(Table, LawsDenormSnapshot.__table__), session=session)
        .values(
            tenant_id=tenant_id,
            parent_id=parent_id,
            name="",
            status="unknown",
            version=None,
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "parent_id"])
    )
    with unscoped():
        await session.execute(placeholder)
    return (await session.execute(stmt)).first()


async def _hand_on_parent(envelope: EventEnvelope) -> None:
    parent = decode(DenormParentSaved, envelope)
    applied = await monotonic_upsert(
        LawsDenormSnapshot,
        key={"tenant_id": parent.tenant_id, "parent_id": parent.parent_id},
        values={"name": parent.name, "status": parent.status},
        version_column="version",
        incoming_version=parent.version,
    )
    if not applied:
        return
    await monotonic_update(
        LawsDenormChild,
        match={"tenant_id": parent.tenant_id, "parent_id": parent.parent_id},
        values={"parent_name": parent.name, "parent_status": parent.status},
        version_column="parent_version",
        incoming_version=parent.version,
    )


async def _hand_on_child(envelope: EventEnvelope) -> None:
    child = decode(DenormChildSaved, envelope)
    snap = await _hand_lock_snapshot(child.tenant_id, child.parent_id)
    await monotonic_upsert(
        LawsDenormChild,
        key={"tenant_id": child.tenant_id, "child_id": child.child_id},
        values={
            "title": child.title,
            "child_status": child.status,
            "parent_id": child.parent_id,
            "parent_name": snap.name,
            "parent_status": snap.status,
            "parent_version": snap.version,
        },
        version_column="child_version",
        incoming_version=child.version,
    )


def _parent_envelope(
    event_id: str, tenant_id: UUID, parent_id: UUID, version: int
) -> dict[str, Any]:
    return {
        "id": event_id,
        "channel": DenormParentSaved.channel,
        "payload": {
            "tenant_id": str(tenant_id),
            "parent_id": str(parent_id),
            "name": f"Platform v{version}",
            "status": "active" if version < 3 else "archived",
            "version": version,
        },
    }


def _child_envelope(
    event_id: str,
    tenant_id: UUID,
    parent_id: UUID,
    child_id: UUID,
    version: int = 1,
    status: str = "active",
) -> dict[str, Any]:
    return {
        "id": event_id,
        "channel": DenormChildSaved.channel,
        "payload": {
            "tenant_id": str(tenant_id),
            "parent_id": str(parent_id),
            "child_id": str(child_id),
            "title": "Ship it",
            "status": status,
            "version": version,
        },
    }


@pytest.mark.asyncio
async def test_denorm_hand_parent_update_racing_child_insert_is_not_lost(
    db_engine: AsyncEngine,
) -> None:
    """Child arrives before parent (placeholder with NULL version); parent v2
    commits concurrently and fans out, so the child row converges to v2."""
    await _ensure_denorm_tables(db_engine)
    sessionmaker = async_sessionmaker(db_engine, expire_on_commit=False)
    opener = _committing_opener(sessionmaker)
    tenant_id, parent_id, child_id = uuid4(), uuid4(), uuid4()

    parent_cb = _denorm_delivery(
        "laws.denorm@parent-race", DenormParentSaved.channel, _hand_on_parent, opener
    )
    child_cb = _denorm_delivery(
        "laws.denorm@child-race", DenormChildSaved.channel, _hand_on_child, opener
    )

    # Child arrives first (snapshot absent -> placeholder with NULL version),
    # then parent v2 arrives and updates both snapshot and child row.
    await child_cb(_child_envelope("c1", tenant_id, parent_id, child_id, version=1))
    await parent_cb(_parent_envelope("p2", tenant_id, parent_id, version=2))
    # Stale parent v1 arrives late -> ignored.
    await parent_cb(_parent_envelope("p1", tenant_id, parent_id, version=1))

    async with sessionmaker() as session:
        with unscoped():
            row = await session.get(LawsDenormChild, (tenant_id, child_id))
    assert row is not None
    assert (row.parent_name, row.parent_version) == ("Platform v2", 2)


async def _wait_until_blocked_or_done(
    sessionmaker: async_sessionmaker[Any],
    holder_pid: int,
    waiter: asyncio.Task[None],
    *,
    timeout: float = 10.0,
) -> bool:
    """Wait until ``waiter`` either finishes or blocks on ``holder_pid``'s lock.

    Returns ``True`` if ``waiter`` was observed blocked on the holder lock.
    """
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if waiter.done():
            return False
        async with sessionmaker() as probe:
            found = await probe.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE :pid = ANY(pg_blocking_pids(pid))"
                ),
                {"pid": holder_pid},
            )
            if int(found.scalar_one()) > 0:
                return True
        await asyncio.sleep(0.01)
    raise AssertionError("parent handler neither finished nor waited on the child tx")


@pytest.mark.asyncio
async def test_denorm_hand_parent_update_waits_for_uncommitted_child_insert(
    db_engine: AsyncEngine,
) -> None:
    """Child inserts a row while holding the snapshot lock; parent v2 arrives
    before child commits and MUST wait on the snapshot lock, then refresh the
    newly committed child row."""
    await _ensure_denorm_tables(db_engine)
    sessionmaker = async_sessionmaker(db_engine, expire_on_commit=False)
    tenant_id, parent_id, child_id = uuid4(), uuid4(), uuid4()
    inserted = asyncio.Event()
    release = asyncio.Event()
    child_pid: list[int] = []

    @asynccontextmanager
    async def held_opener(_name: str) -> AsyncIterator[Any]:
        async with sessionmaker() as session:
            child_pid.append(
                int(
                    (
                        await session.execute(text("SELECT pg_backend_pid()"))
                    ).scalar_one()
                )
            )
            with bind_test_uow(session):
                yield session
            inserted.set()
            await release.wait()
            await session.commit()

    child_cb = _denorm_delivery(
        "laws.denorm@child-wait", DenormChildSaved.channel, _hand_on_child, held_opener
    )
    parent_cb = _denorm_delivery(
        "laws.denorm@parent-wait",
        DenormParentSaved.channel,
        _hand_on_parent,
        _committing_opener(sessionmaker),
    )

    deliveries: list[asyncio.Task[None]] = []
    try:
        deliveries.append(
            asyncio.create_task(
                child_cb(
                    _child_envelope("c1-w", tenant_id, parent_id, child_id, version=1)
                )
            )
        )
        await asyncio.wait_for(inserted.wait(), timeout=5)
        parent_task = asyncio.create_task(
            parent_cb(_parent_envelope("p2-w", tenant_id, parent_id, version=2))
        )
        deliveries.append(parent_task)
        waited = await _wait_until_blocked_or_done(
            sessionmaker, child_pid[0], parent_task
        )
        release.set()
        await asyncio.wait_for(asyncio.gather(*deliveries), timeout=5)
    finally:
        release.set()
        pending = [task for task in deliveries if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    assert waited, "parent handler did not serialise behind the child tx"
    async with sessionmaker() as session:
        with unscoped():
            row = await session.get(LawsDenormChild, (tenant_id, child_id))
    assert row is not None
    assert (row.parent_name, row.parent_version) == ("Platform v2", 2)


# --------------------------------------------------------------------------- #
# Declarative Denormalized projection laws (C-PROJ-06, SANDLOOM-B012)
# --------------------------------------------------------------------------- #


class _NonNullableSnapshot(_LawsBase, TenantScoped):
    __tablename__ = "laws_denorm_non_null_snapshot"

    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    parent_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    name: Mapped[str] = mapped_column(String(50), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


DENORM_PROJECTION = Projection(
    "lawsproj.denorm",
    key=("tenant_id", "child_id"),
    model=LawsDenormChild,
    groups=[
        SourceGroup(
            events={
                DenormChildSaved: full_state(
                    lambda e: {
                        "title": e.title,
                        "child_status": e.status,
                        "parent_id": e.parent_id,
                    }
                )
            },
            aggregate_key="child_id",
            version_field="version",
            version_column="child_version",
            owns=("title", "child_status", "parent_id"),
        )
    ],
    denormalize=[
        Denormalized(
            snapshot=LawsDenormSnapshot,
            snapshot_key=("tenant_id", "parent_id"),
            events={
                DenormParentSaved: full_state(
                    lambda e: {"name": e.name, "status": e.status}
                )
            },
            aggregate_key="parent_id",
            version_field="version",
            snapshot_version_column="version",
            version_column="parent_version",
            join_on={"parent_id": "parent_id"},
            fields={"parent_name": "name", "parent_status": "status"},
            defaults={"name": "", "status": "unknown"},
        )
    ],
    consumer_names={
        DenormChildSaved: "laws.denorm@child",
        DenormParentSaved.channel: "laws.denorm@parent",
    },
)


def _decl_consumer_cb(
    projection: Projection, channel: str, opener: Any, *, name: str | None = None
) -> Any:
    desc = next(c for c in projection.consumers() if c.source_channel == channel)
    if name is not None:
        desc = ProjectionConsumerDescriptor(
            name=name,
            source_channel=desc.source_channel,
            projection=desc.projection,
            handler=desc.handler,
            durable=desc.durable,
            bind_tenant_from=desc.bind_tenant_from,
        )
    return make_consumer_callback(desc, "default", opener)


def test_denormalized_consumer_names_override_and_validation() -> None:
    by_channel = {c.source_channel: c.name for c in DENORM_PROJECTION.consumers()}
    assert by_channel == {
        DenormChildSaved.channel: "laws.denorm@child",
        DenormParentSaved.channel: "laws.denorm@parent",
    }

    # Unknown source in consumer_names is refused (B012).
    with pytest.raises(ProjectionDefinitionError) as refused:
        Projection(
            "lawsproj.bad_names",
            key=("tenant_id", "child_id"),
            model=LawsDenormChild,
            groups=DENORM_PROJECTION.groups,
            consumer_names={"unknown.channel.v1": "x"},
        )
    assert refused.value.sandloom_code == "SANDLOOM-B012"

    # Duplicate consumer names are refused (B012).
    with pytest.raises(ProjectionDefinitionError) as refused_dup:
        Projection(
            "lawsproj.dup_names",
            key=("tenant_id", "child_id"),
            model=LawsDenormChild,
            groups=DENORM_PROJECTION.groups,
            denormalize=DENORM_PROJECTION.denormalize,
            consumer_names={
                DenormChildSaved: "same.name",
                DenormParentSaved: "same.name",
            },
        )
    assert refused_dup.value.sandloom_code == "SANDLOOM-B012"


@pytest.mark.parametrize("bad_kind", ["delta", "tombstone"])
def test_denormalized_refuses_delta_and_tombstone_mappers(bad_kind: str) -> None:
    wrap = delta if bad_kind == "delta" else tombstone
    with pytest.raises(ProjectionDefinitionError) as refused:
        Projection(
            "lawsproj.bad_mapper",
            key=("tenant_id", "child_id"),
            model=LawsDenormChild,
            groups=DENORM_PROJECTION.groups,
            denormalize=[
                Denormalized(
                    snapshot=LawsDenormSnapshot,
                    snapshot_key=("tenant_id", "parent_id"),
                    events={
                        DenormParentSaved: wrap(
                            lambda e: {"name": e.name, "status": e.status}
                        )
                    },
                    aggregate_key="parent_id",
                    version_field="version",
                    snapshot_version_column="version",
                    version_column="parent_version",
                    join_on={"parent_id": "parent_id"},
                    fields={"parent_name": "name", "parent_status": "status"},
                )
            ],
        )
    assert refused.value.sandloom_code == "SANDLOOM-B012"


def test_denormalized_b012_validation_rules() -> None:
    # snapshot_key must start with tenant_id.
    with pytest.raises(ProjectionDefinitionError) as bad_key:
        Projection(
            "lawsproj.bad_snap_key",
            key=("tenant_id", "child_id"),
            model=LawsDenormChild,
            groups=DENORM_PROJECTION.groups,
            denormalize=[
                Denormalized(
                    snapshot=LawsDenormSnapshot,
                    snapshot_key=("parent_id",),
                    events={
                        DenormParentSaved: full_state(
                            lambda e: {"name": e.name, "status": e.status}
                        )
                    },
                    aggregate_key="parent_id",
                    version_field="version",
                    snapshot_version_column="version",
                    version_column="parent_version",
                    join_on={"parent_id": "parent_id"},
                    fields={"parent_name": "name", "parent_status": "status"},
                )
            ],
        )
    assert bad_key.value.sandloom_code == "SANDLOOM-B012"

    # Snapshot version column must be nullable (NULL placeholder version).
    with pytest.raises(ProjectionDefinitionError) as non_null:
        Projection(
            "lawsproj.non_null_snap",
            key=("tenant_id", "child_id"),
            model=LawsDenormChild,
            groups=DENORM_PROJECTION.groups,
            denormalize=[
                Denormalized(
                    snapshot=_NonNullableSnapshot,
                    snapshot_key=("tenant_id", "parent_id"),
                    events={
                        DenormParentSaved: full_state(
                            lambda e: {"name": e.name, "status": e.status}
                        )
                    },
                    aggregate_key="parent_id",
                    version_field="version",
                    snapshot_version_column="version",
                    version_column="parent_version",
                    join_on={"parent_id": "parent_id"},
                    fields={"parent_name": "name", "parent_status": "status"},
                )
            ],
        )
    assert non_null.value.sandloom_code == "SANDLOOM-B012"

    # Denormalized fields cannot collide with SourceGroup.owns.
    with pytest.raises(ProjectionDefinitionError) as overlap:
        Projection(
            "lawsproj.overlap",
            key=("tenant_id", "child_id"),
            model=LawsDenormChild,
            groups=DENORM_PROJECTION.groups,
            denormalize=[
                Denormalized(
                    snapshot=LawsDenormSnapshot,
                    snapshot_key=("tenant_id", "parent_id"),
                    events={
                        DenormParentSaved: full_state(
                            lambda e: {"name": e.name, "status": e.status}
                        )
                    },
                    aggregate_key="parent_id",
                    version_field="version",
                    snapshot_version_column="version",
                    version_column="parent_version",
                    join_on={"parent_id": "parent_id"},
                    fields={"title": "name"},
                )
            ],
        )
    assert overlap.value.sandloom_code == "SANDLOOM-B012"


@pytest.mark.asyncio
async def test_denorm_decl_placeholder_and_fanout_converge(
    db_engine: AsyncEngine,
) -> None:
    """Declarative Denormalized: child arrives before parent (placeholder with
    NULL version, no RPC), parent v2 arrives and fans out, late v1 ignored."""
    await _ensure_denorm_tables(db_engine)
    sessionmaker = async_sessionmaker(db_engine, expire_on_commit=False)
    opener = _committing_opener(sessionmaker)
    tenant_id, parent_id, child_id = uuid4(), uuid4(), uuid4()

    child_cb = _decl_consumer_cb(
        DENORM_PROJECTION, DenormChildSaved.channel, opener, name="decl@child-p"
    )
    parent_cb = _decl_consumer_cb(
        DENORM_PROJECTION, DenormParentSaved.channel, opener, name="decl@parent-p"
    )

    await child_cb(_child_envelope("dc1", tenant_id, parent_id, child_id, version=1))
    async with sessionmaker() as session:
        with unscoped():
            snap = await session.get(LawsDenormSnapshot, (tenant_id, parent_id))
            row = await session.get(LawsDenormChild, (tenant_id, child_id))
    assert snap is not None and snap.version is None
    assert row is not None and row.parent_version is None

    await parent_cb(_parent_envelope("dp2", tenant_id, parent_id, version=2))
    await parent_cb(_parent_envelope("dp1", tenant_id, parent_id, version=1))

    async with sessionmaker() as session:
        with unscoped():
            row = await session.get(LawsDenormChild, (tenant_id, child_id))
    assert row is not None
    assert (row.parent_name, row.parent_version) == ("Platform v2", 2)


@pytest.mark.asyncio
async def test_denorm_decl_parent_update_waits_for_uncommitted_child_insert(
    db_engine: AsyncEngine,
) -> None:
    """Declarative Denormalized lock order (snapshot -> rows): a parent update
    serialises behind an uncommitted child insert holding the snapshot lock."""
    await _ensure_denorm_tables(db_engine)
    sessionmaker = async_sessionmaker(db_engine, expire_on_commit=False)
    tenant_id, parent_id, child_id = uuid4(), uuid4(), uuid4()
    inserted = asyncio.Event()
    release = asyncio.Event()
    child_pid: list[int] = []

    @asynccontextmanager
    async def held_opener(_name: str) -> AsyncIterator[Any]:
        async with sessionmaker() as session:
            child_pid.append(
                int(
                    (
                        await session.execute(text("SELECT pg_backend_pid()"))
                    ).scalar_one()
                )
            )
            with bind_test_uow(session):
                yield session
            inserted.set()
            await release.wait()
            await session.commit()

    child_cb = _decl_consumer_cb(
        DENORM_PROJECTION, DenormChildSaved.channel, held_opener, name="decl@child-w"
    )
    parent_cb = _decl_consumer_cb(
        DENORM_PROJECTION,
        DenormParentSaved.channel,
        _committing_opener(sessionmaker),
        name="decl@parent-w",
    )

    deliveries: list[asyncio.Task[None]] = []
    try:
        deliveries.append(
            asyncio.create_task(
                child_cb(
                    _child_envelope("dc1-w", tenant_id, parent_id, child_id, version=1)
                )
            )
        )
        await asyncio.wait_for(inserted.wait(), timeout=5)
        parent_task = asyncio.create_task(
            parent_cb(_parent_envelope("dp2-w", tenant_id, parent_id, version=2))
        )
        deliveries.append(parent_task)
        waited = await _wait_until_blocked_or_done(
            sessionmaker, child_pid[0], parent_task
        )
        release.set()
        await asyncio.wait_for(asyncio.gather(*deliveries), timeout=5)
    finally:
        release.set()
        pending = [task for task in deliveries if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    assert waited, "declarative parent handler did not serialise behind child tx"
    async with sessionmaker() as session:
        with unscoped():
            row = await session.get(LawsDenormChild, (tenant_id, child_id))
    assert row is not None
    assert (row.parent_name, row.parent_version) == ("Platform v2", 2)


@pytest.mark.asyncio
async def test_denorm_decl_rebuild_applies_b_before_a_and_repairs_stale_rows(
    db_engine: AsyncEngine,
) -> None:
    """Rebuild applies B (denormalized snapshot) BEFORE A (primary rows) and
    repairs a row stuck with stale denormalized fields."""
    await _ensure_denorm_tables(db_engine)
    sessionmaker = async_sessionmaker(db_engine, expire_on_commit=False)
    tenant_id, parent_id, child_id = uuid4(), uuid4(), uuid4()
    order: list[str] = []

    async def list_parents(_tid: UUID) -> list[DenormParentSaved]:
        order.append("B_fetch")
        return [
            DenormParentSaved(
                parent_id=parent_id,
                tenant_id=tenant_id,
                name="Platform v3",
                status="archived",
                version=3,
            )
        ]

    async def list_children(_tid: UUID) -> list[DenormChildSaved]:
        order.append("A_fetch")
        return [
            DenormChildSaved(
                child_id=child_id,
                tenant_id=tenant_id,
                parent_id=parent_id,
                title="Ship it",
                status="active",
                version=1,
            )
        ]

    rebuildable = Projection(
        "lawsproj.denorm_rebuild",
        key=("tenant_id", "child_id"),
        model=LawsDenormChild,
        groups=DENORM_PROJECTION.groups,
        rebuild_from=list_children,
        denormalize=[
            Denormalized(
                snapshot=LawsDenormSnapshot,
                snapshot_key=("tenant_id", "parent_id"),
                events=DENORM_PROJECTION.denormalize[0].events,
                aggregate_key="parent_id",
                version_field="version",
                snapshot_version_column="version",
                version_column="parent_version",
                join_on={"parent_id": "parent_id"},
                fields={"parent_name": "name", "parent_status": "status"},
                defaults={"name": "", "status": "unknown"},
                rebuild_from=list_parents,
            )
        ],
    )

    # Seed a stale child row (parent_version=1).
    async with sessionmaker() as session:
        with unscoped():
            session.add(
                LawsDenormChild(
                    tenant_id=tenant_id,
                    child_id=child_id,
                    title="Ship it",
                    child_status="active",
                    child_version=1,
                    parent_id=parent_id,
                    parent_name="Platform v1",
                    parent_status="active",
                    parent_version=1,
                )
            )
            await session.commit()

    rebuilder = rebuildable.rebuilder()
    assert rebuilder is not None
    rebuilder._open = lambda: _committing_opener(sessionmaker)("default")  # type: ignore[method-assign]
    result = await rebuilder.rebuild_tenant(tenant_id)
    assert result.rows == 1
    assert order == ["B_fetch", "A_fetch"]

    async with sessionmaker() as session:
        with unscoped():
            row = await session.get(LawsDenormChild, (tenant_id, child_id))
    assert row is not None
    assert (row.parent_name, row.parent_status, row.parent_version) == (
        "Platform v3",
        "archived",
        3,
    )
