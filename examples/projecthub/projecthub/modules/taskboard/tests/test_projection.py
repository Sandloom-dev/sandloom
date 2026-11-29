"""End-to-end taskboard projection test.

Drives task/project events through the declarative ``TASKBOARD_INDEX``
projection consumers (durable claim + locked snapshot + version-guarded upsert)
and asserts the cross-module read model converges and is served by one
tenant-scoped query — including duplicate, out-of-order and racing deliveries.
"""

import asyncio
import uuid
from contextlib import asynccontextmanager

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from projecthub.modules.taskboard.projections import TASKBOARD_INDEX
from projecthub.modules.taskboard.services import TaskboardQueryService
from projecthub.shared.contracts.projects_dto import ProjectState
from projecthub.shared.contracts.projects_read_v2 import PROJECTS_READ_V2
from projecthub.shared.contracts.tasks_read_v1 import TASKS_READ_V1

# ``db_engine`` (sandloom.sdk.testing plugin) builds the schema including the core
# consumer-inbox table the durable consumers claim into.
from sandloom.sdk.projections import (  # sandloom: advanced drive projection consumers
    ProjectionConsumerDescriptor,
    make_consumer_callback,
)
from sandloom.sdk.tenant import (  # sandloom: advanced test inspection
    bind_tenant,
    unscoped,
)
from sandloom.sdk.testing import (  # sandloom: advanced bind a unit, skip a race
    bind_test_uow,
    fake_contract,
    skip_unless_db_feature,
)


def _envelope(event_id: str, channel: str, payload: dict) -> dict:
    return {"id": event_id, "channel": channel, "payload": payload}


def _committing_opener(sessionmaker: async_sessionmaker):  # noqa: ANN202
    """A unit opener that commits on success and rolls back on an error."""

    @asynccontextmanager
    async def opener(_name: str):
        async with sessionmaker() as session:
            try:
                with bind_test_uow(session):  # the unit the handler's db() reads
                    yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    return opener


def _delivery(channel: str, opener, *, name: str | None = None):  # noqa: ANN001, ANN202
    """The consumer runtime of one declarative handler: claim, tenant, ``db()``."""
    desc = next(c for c in TASKBOARD_INDEX.consumers() if c.source_channel == channel)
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


@pytest_asyncio.fixture
async def callbacks(db_engine: AsyncEngine):
    sessionmaker = async_sessionmaker(db_engine, expire_on_commit=False)
    opener = _committing_opener(sessionmaker)
    project_id = uuid.uuid4()
    task_cb = _delivery("tasks.task.updated.v1", opener, name="test.taskboard@task")
    project_cb = _delivery(
        "projects.project.updated.v1", opener, name="test.taskboard@project"
    )
    yield task_cb, project_cb, sessionmaker, project_id


@pytest.mark.asyncio
async def test_projection_converges_and_is_served_by_one_query(callbacks) -> None:
    task_cb, project_cb, sessionmaker, project_id = callbacks
    tenant_id = uuid.uuid4()
    task_id = uuid.uuid4()

    def task_payload(version: int, status: str) -> dict:
        return {
            "task_id": str(task_id),
            "tenant_id": str(tenant_id),
            "project_id": str(project_id),
            "title": "Ship it",
            "status": status,
            "version": version,
        }

    # 1) Task created (v1) before project event — creates NULL-version placeholder.
    await task_cb(_envelope("t1", "tasks.task.updated.v1", task_payload(1, "active")))
    # 2) Project renamed (v5) — updates snapshot and fans out across task rows.
    await project_cb(
        _envelope(
            "p5",
            "projects.project.updated.v1",
            {
                "project_id": str(project_id),
                "tenant_id": str(tenant_id),
                "name": "Dev Platform 2",
                "status": "active",
                "version": 5,
            },
        )
    )
    # 3) Task advanced to done (v3).
    await task_cb(_envelope("t3", "tasks.task.updated.v1", task_payload(3, "done")))
    # 4) Duplicate of (3): same event id — skipped by the durable inbox.
    await task_cb(_envelope("t3", "tasks.task.updated.v1", task_payload(3, "done")))
    # 5) Out-of-order older task event (v2) — must NOT roll the row back.
    await task_cb(_envelope("t2", "tasks.task.updated.v1", task_payload(2, "active")))

    # Served by ONE tenant-scoped query — no runtime cross-module join.
    with bind_tenant(tenant_id):
        async with sessionmaker() as session:
            rows = await TaskboardQueryService.find(
                session,
                tenant_id=tenant_id,
                task_status="done",
                project_status="active",
                project_prefix="Dev",
            )
    assert len(rows) == 1
    row = rows[0]
    assert row.task_id == task_id
    assert row.task_status == "done"
    assert row.task_version == 3
    assert row.project_name == "Dev Platform 2"
    assert row.project_version == 5


# --------------------------------------------------------------------------- #
# M2 — concurrent task/project deliveries never strand stale project fields
# --------------------------------------------------------------------------- #
def _project_payload(project_id: uuid.UUID, tenant_id: uuid.UUID, version: int) -> dict:
    return {
        "project_id": str(project_id),
        "tenant_id": str(tenant_id),
        "name": f"Platform v{version}",
        "status": "active" if version < 3 else "archived",
        "version": version,
    }


def _project_state(
    project_id: uuid.UUID, tenant_id: uuid.UUID, version: int
) -> ProjectState:
    return ProjectState.model_validate(_project_payload(project_id, tenant_id, version))


def _task_payload(task_id, tenant_id, project_id, version: int = 1) -> dict:  # noqa: ANN001
    return {
        "task_id": str(task_id),
        "tenant_id": str(tenant_id),
        "project_id": str(project_id),
        "title": "Ship it",
        "status": "active",
        "version": version,
    }


async def _row(sessionmaker, task_id):  # noqa: ANN001, ANN202
    from projecthub.modules.taskboard.models import ProjectTaskQueryIndex

    async with sessionmaker() as session:
        with unscoped():  # test inspection across tenants
            return await session.get(ProjectTaskQueryIndex, task_id)


# A second writer commits while the handler's transaction is open: concurrent
# writers, which SQLite (one writer) does not have; it runs on PostgreSQL.
@skip_unless_db_feature("concurrent_writers")
@pytest.mark.asyncio
async def test_project_update_racing_a_task_insert_is_not_lost(
    db_engine: AsyncEngine,
) -> None:
    """Task arrives before project (NULL-version placeholder, no RPC); project
    v2 commits and fans out over the row, and a late stale v1 is ignored."""
    sessionmaker = async_sessionmaker(db_engine, expire_on_commit=False)
    tenant_id, project_id, task_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    opener = _committing_opener(sessionmaker)
    project_cb = _delivery(
        "projects.project.updated.v1", opener, name="test.taskboard@project-race"
    )
    task_cb = _delivery(
        "tasks.task.created.v1", opener, name="test.taskboard@task-race"
    )

    await task_cb(
        _envelope(
            "t1",
            "tasks.task.created.v1",
            _task_payload(task_id, tenant_id, project_id),
        )
    )
    await project_cb(
        _envelope(
            "p2",
            "projects.project.updated.v1",
            _project_payload(project_id, tenant_id, 2),
        )
    )
    await project_cb(
        _envelope(
            "p1",
            "projects.project.updated.v1",
            _project_payload(project_id, tenant_id, 1),
        )
    )

    row = await _row(sessionmaker, task_id)
    assert row is not None
    assert (row.project_name, row.project_version) == ("Platform v2", 2)


@pytest.mark.asyncio
async def test_project_update_waits_for_an_uncommitted_task_insert(
    db_engine: AsyncEngine,
) -> None:
    """Opposite interleaving: the task row is inserted but NOT committed when
    the project event runs; the project handler must serialise behind it and
    then refresh the (now committed) row."""
    sessionmaker = async_sessionmaker(db_engine, expire_on_commit=False)
    tenant_id, project_id, task_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    inserted = asyncio.Event()
    release = asyncio.Event()

    @asynccontextmanager
    async def held_opener(_name: str):
        """The task delivery's unit: its transaction stays open until released."""
        async with sessionmaker() as session:
            with bind_test_uow(session):
                yield session
            inserted.set()  # the handler returned: the row is inserted, not committed
            await release.wait()
            await session.commit()

    task_cb = _delivery(
        "tasks.task.created.v1", held_opener, name="test.taskboard@task-wait"
    )
    project_cb = _delivery(
        "projects.project.updated.v1",
        _committing_opener(sessionmaker),
        name="test.taskboard@project-wait",
    )
    deliveries: list[asyncio.Task[None]] = []
    try:
        deliveries.append(
            asyncio.create_task(
                task_cb(
                    _envelope(
                        "t1",
                        "tasks.task.created.v1",
                        _task_payload(task_id, tenant_id, project_id),
                    )
                )
            )
        )
        await asyncio.wait_for(inserted.wait(), timeout=5)
        project_delivery = asyncio.create_task(
            project_cb(
                _envelope(
                    "p2",
                    "projects.project.updated.v1",
                    _project_payload(project_id, tenant_id, 2),
                )
            )
        )
        deliveries.append(project_delivery)
        await asyncio.sleep(0.3)
        waited = not project_delivery.done()
        release.set()
        await asyncio.wait_for(asyncio.gather(*deliveries), timeout=5)
    finally:
        release.set()
        for delivery in deliveries:
            delivery.cancel()
    assert waited, "project handler did not serialise behind the task tx"

    row = await _row(sessionmaker, task_id)
    assert row is not None
    assert (row.project_name, row.project_version) == ("Platform v2", 2)


@pytest.mark.asyncio
async def test_rebuild_refreshes_stale_project_fields(db_uow) -> None:
    """A row already stuck with stale project data is repaired by a rebuild
    (projects are rebuilt before tasks and re-fanned over existing rows)."""
    from sqlalchemy import insert

    from projecthub.modules.taskboard.models import ProjectTaskQueryIndex

    tenant_id, project_id, task_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with unscoped():  # seed a stale row
        await db_uow.execute(
            insert(ProjectTaskQueryIndex).values(
                task_id=task_id,
                tenant_id=tenant_id,
                task_title="Ship it",
                task_status="active",
                task_version=1,
                project_id=project_id,
                project_name="Platform v1",
                project_status="active",
                project_version=1,
            )
        )

    @asynccontextmanager
    async def _open_uow():
        yield db_uow  # the test's unit: ``db()`` is already bound to it

    class _Read:
        async def list_for_tenant(self, _tenant: uuid.UUID) -> list[ProjectState]:
            return [_project_state(project_id, tenant_id, 3)]

    class _Tasks:
        async def list_for_tenant(self, _tenant: uuid.UUID) -> list[dict]:
            return [_task_payload(task_id, tenant_id, project_id, version=1)]

    rebuilder = TASKBOARD_INDEX.rebuilder()
    assert rebuilder is not None
    rebuilder._open = _open_uow  # type: ignore[method-assign]
    with (
        fake_contract(PROJECTS_READ_V2, _Read()),
        fake_contract(TASKS_READ_V1, _Tasks()),
    ):
        result = await rebuilder.rebuild_tenant(tenant_id)
    assert result.rows == 1
    with unscoped():  # test inspection across tenants
        row = await db_uow.get(ProjectTaskQueryIndex, task_id)
    assert row is not None
    assert (row.project_name, row.project_status, row.project_version) == (
        "Platform v3",
        "archived",
        3,
    )
