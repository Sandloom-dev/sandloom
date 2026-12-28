"""The planner's ORM-policy probe sees listeners added after it was built.

``policy_reason`` reads the ``Session`` class listeners through one probe
``Session`` built once per process (not one per planned read). That is sound
only because SQLAlchemy applies class-level listeners to EXISTING instances
too; these tests pin it, so a SQLAlchemy upgrade that changed it fails here
instead of letting a newly installed row filter be skipped by the optimized
executor.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import Session

import sandloom.core.tenant  # noqa: F401 - installs the kernel's tenant guard
from sandloom.core.sql_alchemy import planner_safety


@pytest.fixture(scope="module")
def engine() -> Any:
    # Never connects: policy_reason reads listeners and options only.
    return create_async_engine("postgresql+asyncpg://u:p@localhost:1/none")


@pytest.mark.parametrize(
    ("event_name", "reason"),
    [
        ("do_orm_execute", "custom ORM execute listener"),
        ("after_begin", "custom ORM session listener"),
        ("loaded_as_persistent", "custom ORM session listener"),
    ],
)
def test_a_listener_added_after_the_probe_disables_the_optimized_path(
    engine: Any, event_name: str, reason: str
) -> None:
    probe = planner_safety._session_probe()
    assert planner_safety.policy_reason(engine, []) is None

    def policy(*_args: Any) -> None:
        pass

    event.listen(Session, event_name, policy)
    try:
        assert planner_safety._session_probe() is probe  # built once ...
        found = planner_safety.policy_reason(engine, [])
        assert found is not None and found.startswith(reason)  # ... sees it
    finally:
        event.remove(Session, event_name, policy)
    assert planner_safety.policy_reason(engine, []) is None


def test_the_probe_is_built_once_per_process(
    monkeypatch: pytest.MonkeyPatch, engine: Any
) -> None:
    monkeypatch.setattr(planner_safety, "_PROBE", None)
    built: list[Any] = []
    real = planner_safety.Session

    def counting_session(*args: Any, **kwargs: Any) -> Session:
        session = real(*args, **kwargs)
        built.append(session)
        return session

    monkeypatch.setattr(planner_safety, "Session", counting_session)
    for _ in range(3):
        assert planner_safety.policy_reason(engine, []) is None
    assert len(built) == 1


def test_a_case_insensitive_column_is_native_as_a_result_like_citext(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``CaseInsensitiveText`` is ``citext`` on PostgreSQL: a result column keeps
    the optimized path; a key, filter or order column needs bind processing."""
    import sqlalchemy as sa

    import sandloom.core.sql_alchemy.planner_safety as safety
    from sandloom.core.sql_alchemy.planner_safety import optimized_reason
    from sandloom.core.sql_alchemy.portable import CaseInsensitiveText

    # Only the column-type rule is under test, not the engine's listeners.
    monkeypatch.setattr(safety, "policy_reason", lambda *_a: None)

    table = sa.Table(
        "probe_people",
        sa.MetaData(),
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("email", CaseInsensitiveText, nullable=False),
    )
    engine = sa.create_engine("sqlite://")
    columns = [table.c.id, table.c.email]
    assert optimized_reason(engine, [], columns) is None
    reason = optimized_reason(engine, [], columns, parameters=[table.c.email])
    assert reason is not None and "email" in reason


def test_a_utc_time_key_goes_general_a_keyset_column_stays_native(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Slice 8a: ``UtcDateTime`` refuses a naive time in its bind processing,
    which the raw executor skips. A caller's key, filter or constant of that
    type takes the general executor; a keyset (order) column, whose value was
    read back aware from the last page, stays on the raw executor."""
    import sqlalchemy as sa

    import sandloom.core.sql_alchemy.planner_safety as safety
    from sandloom.core.sql_alchemy.planner_safety import optimized_reason
    from sandloom.core.sql_alchemy.portable import UtcDateTime

    monkeypatch.setattr(safety, "policy_reason", lambda *_a: None)
    table = sa.Table(
        "probe_stamps",
        sa.MetaData(),
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("at", UtcDateTime(), nullable=False),
    )
    engine = sa.create_engine("sqlite://")
    columns = [table.c.id, table.c.at]
    assert optimized_reason(engine, [], columns) is None
    at = table.c.at
    assert optimized_reason(engine, [], columns, parameters=[at], ordered=[at]) is None
    for bound in ({"parameters": [at]}, {"constants": [(at, None)]}):
        reason = optimized_reason(engine, [], columns, **bound)  # type: ignore[arg-type]
        assert reason is not None and "naive" in reason
