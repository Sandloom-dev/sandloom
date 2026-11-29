"""Declarative ``project_task_query_index`` projection with denormalised projects.

Uses S4 generated event views from ``projecthub.shared.events`` and
:class:`Denormalized` so both task and project writers serialise on the local
``ProjectSnapshot`` row (lock order: snapshot -> task rows; missing snapshot
creates a placeholder with ``NULL`` version and no RPC). Rebuilds read through
``projects.read.v2`` and ``tasks.read.v1``, applying projects before tasks.
"""

from __future__ import annotations

from uuid import UUID

from projecthub.shared.contracts.projects_read_v2 import PROJECTS_READ_V2
from projecthub.shared.contracts.tasks_read_v1 import TASKS_READ_V1
from projecthub.shared.events.projects_project_created_v1 import ProjectCreated
from projecthub.shared.events.projects_project_updated_v1 import ProjectUpdated
from projecthub.shared.events.tasks_task_created_v1 import TaskCreated
from projecthub.shared.events.tasks_task_updated_v1 import TaskUpdated
from sandloom.sdk import Contract
from sandloom.sdk.projections import (
    Denormalized,  # sandloom: advanced declarative denormalised snapshot
    Projection,
    SourceGroup,
    full_state,
)

from .models import ProjectSnapshot, ProjectTaskQueryIndex

#: The projection this module owns.
PROJECTION_NAME = "project_task_query_index"

projects = Contract(PROJECTS_READ_V2)
tasks = Contract(TASKS_READ_V1)


def _task_fields(event: TaskCreated | TaskUpdated) -> dict[str, object]:
    return {
        "task_title": event.title,
        "task_status": event.status,
        "project_id": event.project_id,
    }


def _project_fields(event: ProjectCreated | ProjectUpdated) -> dict[str, str]:
    return {"name": event.name, "status": event.status}


async def _list_projects(tenant_id: UUID) -> list[ProjectUpdated]:
    rows = await projects.list_for_tenant(tenant_id)
    return [
        ProjectUpdated(
            project_id=row.project_id,
            tenant_id=tenant_id,
            name=row.name,
            status=row.status,
            version=row.version,
        )
        for row in rows
    ]


async def _list_tasks(tenant_id: UUID) -> list[TaskUpdated]:
    rows = await tasks.list_for_tenant(tenant_id)
    return [
        TaskUpdated(
            task_id=UUID(str(row["task_id"])),
            tenant_id=UUID(str(row["tenant_id"])),
            project_id=UUID(str(row["project_id"])),
            title=str(row["title"]),
            status=str(row["status"]),
            version=int(row["version"]),
        )
        for row in rows
    ]


TASKBOARD_INDEX = Projection(
    PROJECTION_NAME,
    key=("tenant_id", "task_id"),
    model=ProjectTaskQueryIndex,
    groups=[
        SourceGroup(
            events={
                TaskCreated: full_state(_task_fields),
                TaskUpdated: full_state(_task_fields),
            },
            aggregate_key="task_id",
            version_field="version",
            version_column="task_version",
            owns=("task_title", "task_status", "project_id"),
        )
    ],
    denormalize=[
        Denormalized(
            snapshot=ProjectSnapshot,
            snapshot_key=("tenant_id", "project_id"),
            events={
                ProjectCreated: full_state(_project_fields),
                ProjectUpdated: full_state(_project_fields),
            },
            aggregate_key="project_id",
            version_field="version",
            snapshot_version_column="version",
            version_column="project_version",
            join_on={"project_id": "project_id"},
            fields={"project_name": "name", "project_status": "status"},
            defaults={"name": "", "status": "unknown"},
            rebuild_from=_list_projects,
        )
    ],
    rebuild_from=_list_tasks,
    consumer_names={
        TaskCreated: "taskboard.ptqi@task.created",
        TaskUpdated: "taskboard.ptqi@task.updated",
        ProjectCreated: "taskboard.ptqi@project.created",
        ProjectUpdated: "taskboard.ptqi@project.updated",
    },
)
