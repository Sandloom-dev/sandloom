"""``Base`` defaults ``relationship()`` loading to ``lazy="raise_on_sql"``.

Accessing an unloaded relationship raises ``InvalidRequestError`` before an
async session can emit hidden SQL and fail with ``MissingGreenlet`` (or
silently run N+1 queries in sync code). Explicit eager loads
(``selectinload``, ``joinedload``) and explicit ``lazy=`` strategies keep
working as declared.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator

import pytest
import pytest_asyncio
from sqlalchemy import ForeignKey, MetaData, create_engine, select
from sqlalchemy.exc import InvalidRequestError, MissingGreenlet, StatementError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    create_async_engine,
)
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    WriteOnlyMapped,
    backref,
    joinedload,
    mapped_column,
    relationship,
    selectinload,
)

from sandloom.core.sql_alchemy.base import Base
from sandloom.core.sql_alchemy.columns import new_id


class _Models(Base):
    """Shared ``Base`` behaviour on an isolated ``MetaData``."""

    __abstract__ = True
    metadata = MetaData()


class _Plain(DeclarativeBase):
    """A plain SQLAlchemy base without ``Base``'s ``raise_on_sql`` default."""


class Order(_Models):
    __tablename__ = "lazy_guard_orders"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    label: Mapped[str]
    items: Mapped[list[OrderItem]] = relationship(back_populates="order")
    eager_items: Mapped[list[EagerItem]] = relationship(
        back_populates="order", lazy="selectin"
    )
    write_only_items: WriteOnlyMapped[WriteOnlyItem] = relationship(
        back_populates="order", lazy="write_only"
    )
    strict_items: Mapped[list[StrictRaiseItem]] = relationship(
        back_populates="order", lazy="raise"
    )


class OrderItem(_Models):
    __tablename__ = "lazy_guard_order_items"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("lazy_guard_orders.id"))
    sku: Mapped[str]
    order: Mapped[Order] = relationship(back_populates="items")


class EagerItem(_Models):
    __tablename__ = "lazy_guard_eager_items"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("lazy_guard_orders.id"))
    sku: Mapped[str]
    order: Mapped[Order] = relationship(back_populates="eager_items", lazy="joined")


class WriteOnlyItem(_Models):
    __tablename__ = "lazy_guard_write_only_items"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("lazy_guard_orders.id"))
    sku: Mapped[str]
    order: Mapped[Order] = relationship(back_populates="write_only_items")


class StrictRaiseItem(_Models):
    __tablename__ = "lazy_guard_strict_raise_items"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("lazy_guard_orders.id"))
    sku: Mapped[str]
    order: Mapped[Order] = relationship(back_populates="strict_items", lazy="raise")


# Backref ordering: child declared BEFORE parent.
class ChildBeforeParent(_Models):
    __tablename__ = "lazy_guard_child_before_parent"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    parent_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("lazy_guard_parent_after_child.id")
    )


class ParentAfterChild(_Models):
    __tablename__ = "lazy_guard_parent_after_child"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    kids: Mapped[list[ChildBeforeParent]] = relationship(backref="parent")


# Backref ordering: parent declared BEFORE child, with both default and explicit lazy.
class ParentBeforeChild(_Models):
    __tablename__ = "lazy_guard_parent_before_child"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    kids: Mapped[list[ChildAfterParent]] = relationship(backref=backref("parent"))
    joined_kids: Mapped[list[JoinedChildAfterParent]] = relationship(
        backref=backref("parent", lazy="joined"), lazy="selectin"
    )


class ChildAfterParent(_Models):
    __tablename__ = "lazy_guard_child_after_parent"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    parent_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("lazy_guard_parent_before_child.id")
    )


class JoinedChildAfterParent(_Models):
    __tablename__ = "lazy_guard_joined_child_after_parent"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    parent_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("lazy_guard_parent_before_child.id")
    )


# Plain DeclarativeBase models to contrast with Base.
class PlainOrder(_Plain):
    __tablename__ = "lazy_guard_plain_orders"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    items: Mapped[list[PlainOrderItem]] = relationship(back_populates="order")


class PlainOrderItem(_Plain):
    __tablename__ = "lazy_guard_plain_order_items"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("lazy_guard_plain_orders.id")
    )
    order: Mapped[PlainOrder] = relationship(back_populates="items")


@pytest_asyncio.fixture
async def async_engine() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(_Models.metadata.create_all)
        await conn.run_sync(_Plain.metadata.create_all)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def sync_session() -> Iterator[Session]:
    engine = create_engine("sqlite://")
    _Models.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


# --------------------------------------------------------------------------- #
# Async guard: InvalidRequestError before MissingGreenlet
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_unloaded_relationship_raises_invalid_request_not_missing_greenlet(
    async_engine: AsyncEngine,
) -> None:
    """Accessing an unloaded one-to-many or many-to-one relationship on a
    ``Base`` model raises ``InvalidRequestError`` with ``raise_on_sql``,
    before SQLAlchemy attempts async I/O and hits ``MissingGreenlet``."""
    order_id = new_id()
    item_id = new_id()
    async with AsyncSession(async_engine, expire_on_commit=False) as s:
        s.add(Order(id=order_id, label="A", items=[OrderItem(id=item_id, sku="SKU-1")]))
        await s.commit()

    async with AsyncSession(async_engine, expire_on_commit=False) as s:
        order = await s.scalar(select(Order).where(Order.id == order_id))
        assert order is not None
        with pytest.raises(InvalidRequestError, match="raise_on_sql"):
            _ = order.items

    async with AsyncSession(async_engine, expire_on_commit=False) as s:
        item = await s.scalar(select(OrderItem).where(OrderItem.id == item_id))
        assert item is not None
        with pytest.raises(InvalidRequestError, match="raise_on_sql"):
            _ = item.order


@pytest.mark.asyncio
async def test_plain_base_without_guard_hits_missing_greenlet(
    async_engine: AsyncEngine,
) -> None:
    """Contrast: a plain ``DeclarativeBase`` still triggers ``MissingGreenlet``
    on an unloaded relationship in ``AsyncSession``."""
    order_id = new_id()
    async with AsyncSession(async_engine, expire_on_commit=False) as s:
        s.add(PlainOrder(id=order_id, items=[PlainOrderItem()]))
        await s.commit()

    async with AsyncSession(async_engine, expire_on_commit=False) as s:
        order = await s.scalar(select(PlainOrder).where(PlainOrder.id == order_id))
        assert order is not None
        with pytest.raises((MissingGreenlet, StatementError)) as exc_info:
            _ = order.items
        exc = exc_info.value
        assert isinstance(exc, MissingGreenlet) or (
            isinstance(exc, StatementError) and isinstance(exc.orig, MissingGreenlet)
        )


# --------------------------------------------------------------------------- #
# Eager loading with selectinload / joinedload
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_selectinload_and_joinedload_work_in_async_session(
    async_engine: AsyncEngine,
) -> None:
    order_id = new_id()
    item_id = new_id()
    async with AsyncSession(async_engine, expire_on_commit=False) as s:
        s.add(Order(id=order_id, label="B", items=[OrderItem(id=item_id, sku="SKU-2")]))
        await s.commit()

    async with AsyncSession(async_engine, expire_on_commit=False) as s:
        order = await s.scalar(
            select(Order).options(selectinload(Order.items)).where(Order.id == order_id)
        )
        assert order is not None
        assert [i.sku for i in order.items] == ["SKU-2"]

    async with AsyncSession(async_engine, expire_on_commit=False) as s:
        item = await s.scalar(
            select(OrderItem)
            .options(joinedload(OrderItem.order))
            .where(OrderItem.id == item_id)
        )
        assert item is not None
        assert item.order.label == "B"

    async with AsyncSession(async_engine, expire_on_commit=False) as s:
        result = await s.scalars(
            select(Order).options(joinedload(Order.items)).where(Order.id == order_id)
        )
        order = result.unique().one()
        assert [i.sku for i in order.items] == ["SKU-2"]


# --------------------------------------------------------------------------- #
# raise_on_sql semantics: in-memory and identity-map hits stay readable
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_raise_on_sql_allows_newly_attached_and_identity_map_objects(
    async_engine: AsyncEngine,
) -> None:
    """``raise_on_sql`` only raises when SQL would be emitted: objects attached
    in Python or already present in the session identity map stay readable."""
    order_id = new_id()
    item_id = new_id()
    async with AsyncSession(async_engine, expire_on_commit=False) as s:
        order = Order(
            id=order_id, label="C", items=[OrderItem(id=item_id, sku="SKU-3")]
        )
        s.add(order)
        await s.flush()
        assert [i.sku for i in order.items] == ["SKU-3"]
        await s.commit()

    # Load Order into the session identity map first, then fetch OrderItem:
    # item.order resolves from the identity map with zero SQL.
    async with AsyncSession(async_engine, expire_on_commit=False) as s:
        loaded_order = await s.scalar(select(Order).where(Order.id == order_id))
        loaded_item = await s.scalar(select(OrderItem).where(OrderItem.id == item_id))
        assert loaded_order is not None
        assert loaded_item is not None
        assert loaded_item.order is loaded_order


# --------------------------------------------------------------------------- #
# Sync session N+1 guard
# --------------------------------------------------------------------------- #


def test_sync_session_also_refuses_implicit_lazy_load(sync_session: Session) -> None:
    order_id = new_id()
    sync_session.add(Order(id=order_id, label="S", items=[OrderItem(sku="SKU-S")]))
    sync_session.commit()
    sync_session.expire_all()

    order = sync_session.scalar(select(Order).where(Order.id == order_id))
    assert order is not None
    with pytest.raises(InvalidRequestError, match="raise_on_sql"):
        _ = order.items

    loaded = sync_session.scalar(
        select(Order).options(selectinload(Order.items)).where(Order.id == order_id)
    )
    assert loaded is not None
    assert [i.sku for i in loaded.items] == ["SKU-S"]


# --------------------------------------------------------------------------- #
# Explicit lazy= strategies and backrefs
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_explicit_lazy_strategies_are_preserved(
    async_engine: AsyncEngine,
) -> None:
    order_id = new_id()
    eager_id = new_id()
    strict_id = new_id()
    async with AsyncSession(async_engine, expire_on_commit=False) as s:
        s.add(
            Order(
                id=order_id,
                label="E",
                eager_items=[EagerItem(id=eager_id, sku="E-1")],
                strict_items=[StrictRaiseItem(id=strict_id, sku="R-1")],
            )
        )
        await s.commit()

    async with AsyncSession(async_engine, expire_on_commit=False) as s:
        order = await s.scalar(select(Order).where(Order.id == order_id))
        assert order is not None
        # lazy="selectin" loads automatically
        assert [i.sku for i in order.eager_items] == ["E-1"]
        # lazy="write_only" stays write_only
        assert Order.__mapper__.relationships["write_only_items"].lazy == "write_only"
        # lazy="raise" stays "raise" (raises even when Order is in identity map)
        strict_item = await s.scalar(
            select(StrictRaiseItem).where(StrictRaiseItem.id == strict_id)
        )
        assert strict_item is not None
        with pytest.raises(InvalidRequestError, match="lazy='raise'"):
            _ = strict_item.order

    async with AsyncSession(async_engine, expire_on_commit=False) as s:
        eager_item = await s.scalar(select(EagerItem).where(EagerItem.id == eager_id))
        assert eager_item is not None
        # lazy="joined" loads automatically
        assert eager_item.order.label == "E"


@pytest.mark.asyncio
async def test_backref_relationships_default_to_raise_on_sql_in_both_orders(
    async_engine: AsyncEngine,
) -> None:
    p_after_id = new_id()
    c_before_id = new_id()
    p_before_id = new_id()
    c_after_id = new_id()
    j_after_id = new_id()

    async with AsyncSession(async_engine, expire_on_commit=False) as s:
        s.add(ParentAfterChild(id=p_after_id, kids=[ChildBeforeParent(id=c_before_id)]))
        s.add(
            ParentBeforeChild(
                id=p_before_id,
                kids=[ChildAfterParent(id=c_after_id)],
                joined_kids=[JoinedChildAfterParent(id=j_after_id)],
            )
        )
        await s.commit()

    async with AsyncSession(async_engine, expire_on_commit=False) as s:
        c_before = await s.scalar(
            select(ChildBeforeParent).where(ChildBeforeParent.id == c_before_id)
        )
        assert c_before is not None
        with pytest.raises(InvalidRequestError, match="raise_on_sql"):
            _ = c_before.parent  # type: ignore[attr-defined]

    async with AsyncSession(async_engine, expire_on_commit=False) as s:
        c_after = await s.scalar(
            select(ChildAfterParent).where(ChildAfterParent.id == c_after_id)
        )
        assert c_after is not None
        with pytest.raises(InvalidRequestError, match="raise_on_sql"):
            _ = c_after.parent  # type: ignore[attr-defined]

    async with AsyncSession(async_engine, expire_on_commit=False) as s:
        j_after = await s.scalar(
            select(JoinedChildAfterParent).where(
                JoinedChildAfterParent.id == j_after_id
            )
        )
        assert j_after is not None
        # Explicit lazy="joined" on backref() is preserved
        assert j_after.parent.id == p_before_id  # type: ignore[attr-defined]
