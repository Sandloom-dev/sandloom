"""Database-portable SQLAlchemy column types and wall-clock expression.

Part of :mod:`sandloom.core.sql_alchemy.portable`; business modules import
these from :mod:`sandloom.sdk.data`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import DateTime, String
from sqlalchemy.engine import Dialect
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.compiler import SQLCompiler, StrSQLCompiler
from sqlalchemy.sql.functions import FunctionElement
from sqlalchemy.sql.type_api import to_instance
from sqlalchemy.types import ARRAY, TypeDecorator, TypeEngine

from sandloom.core.sql_alchemy.portable_dialect import (
    UnsupportedSqlForm,
    _feature_member,
    _require,
    _written,
    aware_times,
)


class CaseInsensitiveText(TypeDecorator[str]):
    """Text that compares, sorts and enforces uniqueness without regard to case.

    The stored value keeps the case it was written with: ``Ann@Example.com``
    reads back as written and is equal to ``ann@example.com``.
    ``CaseInsensitiveText(80)`` caps the length where the database stores one.
    How far case folding reaches is the database's: PostgreSQL's ``citext``
    folds every letter, SQLite's ``NOCASE`` only ASCII letters.
    """

    impl = String
    cache_ok = True

    def __init__(self, length: int | None = None) -> None:
        super().__init__(length)
        self.length = length

    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[Any]:
        """The database's own type for this column, from its renderer."""
        form = _require(dialect.name, "CaseInsensitiveText")
        type_ = form.case_insensitive_text(self.length)
        if type_ is None:
            raise UnsupportedSqlForm("CaseInsensitiveText", dialect.name)
        return dialect.type_descriptor(type_)


class NaiveDateTimeError(ValueError):
    """A naive ``datetime`` bound to a :class:`UtcDateTime` column: its
    instant is not known (PostgreSQL would read it in the process's local
    time zone, SQLite as UTC), so it is refused rather than guessed."""

    def __init__(self, value: datetime) -> None:
        super().__init__(
            f"a naive datetime ({value.isoformat()}) bound to a UtcDateTime "
            "column: pass an aware one, e.g. datetime.now(UTC) or "
            "value.replace(tzinfo=UTC)"
        )


def _refuse_naive(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        raise NaiveDateTimeError(value)
    return value


class UtcDateTime(TypeDecorator[datetime]):
    """A timezone-aware time: always read back aware, in UTC on asyncpg and
    SQLite.

    The column is ``DateTime(timezone=True)`` (``TIMESTAMP WITH TIME ZONE`` on
    PostgreSQL, which keeps the instant and returns an aware value: in UTC
    on asyncpg, in the session's ``TimeZone`` on psycopg). There
    (the renderer's ``aware_times``) the type converts nothing. A database
    that keeps no offset (SQLite stores the text of the time) hands back a
    naive value: there this type writes an aware time in UTC and attaches UTC
    to what it reads, so a module compares and orders the same aware values on
    every database. An expression typed ``UtcDateTime`` that PostgreSQL
    answers as ``timestamp without time zone`` (``... AT TIME ZONE 'UTC'``)
    reads back naive there. Bind aware times: a naive one has no known instant (on
    PostgreSQL asyncpg would read it in the process's local time zone, on
    SQLite it would mean UTC), so it is refused with
    :class:`NaiveDateTimeError`, in a value and in a comparison alike. The
    planner's raw executor, which skips bind processing, takes no caller's
    value of this type: such a key or filter runs on the general executor.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    # SQLAlchemy memoises both processors per dialect: the fact is read once.
    def bind_processor(self, dialect: Dialect) -> Any:
        """Where the database keeps the instant (``aware_times``), only the
        refusal of a naive time; elsewhere :meth:`process_bind_param`."""
        if not aware_times(dialect.name):
            return super().bind_processor(dialect)
        impl = self.impl_instance.bind_processor(dialect)
        if impl is None:
            return _refuse_naive
        return lambda value: impl(_refuse_naive(value))

    def result_processor(self, dialect: Dialect, coltype: Any) -> Any:
        """Where the DBAPI reads aware values (``aware_times``), the
        column's own processor (none on asyncpg); elsewhere
        :meth:`process_result_value`."""
        if not aware_times(dialect.name):
            return super().result_processor(dialect, coltype)
        return self.impl_instance.result_processor(dialect, coltype)

    def process_bind_param(
        self, value: datetime | None, dialect: Dialect
    ) -> datetime | None:
        """An aware value as the same instant in UTC; a naive one refused."""
        # The same instant in UTC: SQLite stores the text of the time and
        # drops the offset.
        if value is None:
            return value
        if value.tzinfo is None:
            raise NaiveDateTimeError(value)
        return value.astimezone(UTC)

    def coerce_compared_value(self, op: Any, value: Any) -> Any:
        """A time compared with the column is bound as this type (an aware
        time is required); anything else (``column - timedelta(...)``) as
        ``DateTime`` would bind it (an interval)."""
        if isinstance(value, datetime):
            return self
        return self.impl_instance.coerce_compared_value(op, value)

    def process_result_value(
        self, value: datetime | None, dialect: Dialect
    ) -> datetime | None:
        """A loaded value with UTC attached when the database kept no offset."""
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value


class WallClock(FunctionElement[datetime]):
    """The database's clock when the statement runs ("now, at the call").

    A column's ``server_default=WallClock()`` or ``onupdate=WallClock()``,
    and "now" in a statement: ``.values(revoked_at=WallClock())``,
    ``.where(Model.expires_at > WallClock())``. Each database's renderer
    writes it (:meth:`SqlDialect.wall_clock`): PostgreSQL
    ``clock_timestamp()``, SQLite the current UTC time to the millisecond in
    the text a bound ``UtcDateTime`` has. Unlike a transaction's start time
    (``now()``), rows one transaction writes get ordered times; order ties by
    a UUIDv7 id. A module writes it instead of ``func.now()``, which SQLite
    answers in whole seconds (SANDLOOM-C031).
    """

    type = UtcDateTime()
    name = "wall_clock"
    inherit_cache = True


@compiles(WallClock)
def _compile_wall_clock(_element: WallClock, compiler: SQLCompiler, **_kw: Any) -> str:
    if isinstance(compiler, StrSQLCompiler):
        # ``str(statement)`` only: SQLAlchemy's stringifier names no database,
        # so neither does this. Compiling for a dialect without a renderer,
        # SQLAlchemy's bare ``DefaultDialect()`` ('default') included, refuses
        # below, so no DDL or executed statement ever carries this text.
        return "wall_clock()"
    dialect = compiler.dialect.name
    sql = _require(dialect, "WallClock").wall_clock()
    if not sql:
        raise UnsupportedSqlForm("WallClock", dialect)
    return sql


class Array(TypeDecorator[list[Any]]):
    """A column holding a list of ``item_type`` values (feature ``arrays``).

    ``tags: Mapped[list[str]] = mapped_column(Array(String(40)))``. The
    database stores it as its own array type (PostgreSQL ``VARCHAR(40)[]``);
    a database without arrays refuses the column when its DDL or a statement
    is compiled (SANDLOOM-R015), and startup refuses a module whose table has
    one on such an instance (SANDLOOM-B033). Find a row by an item with
    ``sqlalchemy.any_``: ``select(T).where(value == any_(T.tags))``.
    """

    impl = ARRAY
    cache_ok = True

    def __init__(self, item_type: TypeEngine[Any] | type[TypeEngine[Any]]) -> None:
        item = to_instance(item_type)
        if isinstance(item, (Array, ARRAY)):
            raise TypeError("Array(item_type): an item type is not itself an array")
        super().__init__(item)
        self.item_type = item

    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[Any]:
        """The database's own array type, from its renderer."""
        type_ = _feature_member(dialect.name, "Array", "array_type")(self.item_type)
        return dialect.type_descriptor(_written(type_, "Array", dialect.name))

    @property
    def python_type(self) -> type[list[Any]]:
        """``list``: a value of the column is a list of items."""
        return list
