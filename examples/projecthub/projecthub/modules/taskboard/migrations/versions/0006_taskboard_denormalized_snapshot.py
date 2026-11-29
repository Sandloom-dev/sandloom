"""taskboard: nullable denormalized versions and tenant-prefixed unique keys

Revision ID: 0006_taskboard
Revises: 0005_taskboard
Create Date: 2026-11-29 15:00:00.000000

Supports the declarative ``Denormalized`` projection: placeholder snapshot rows
carry ``NULL`` version until the first project event arrives, and both tables
expose tenant-first unique constraints for ``ON CONFLICT (tenant_id, ...)``.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_taskboard"
down_revision: str | Sequence[str] | None = "0005_taskboard"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "taskboard_project_snapshot",
        "version",
        existing_type=sa.BigInteger(),
        nullable=True,
    )
    op.alter_column(
        "taskboard_project_task_query_index",
        "project_version",
        existing_type=sa.BigInteger(),
        nullable=True,
    )
    op.create_unique_constraint(
        "uq_taskboard_snapshot_tenant_project",
        "taskboard_project_snapshot",
        ["tenant_id", "project_id"],
    )
    op.create_unique_constraint(
        "uq_taskboard_ptqi_tenant_task",
        "taskboard_project_task_query_index",
        ["tenant_id", "task_id"],
    )
    op.drop_index(
        op.f("ix_taskboard_project_snapshot_tenant_id"),
        table_name="taskboard_project_snapshot",
    )
    op.drop_index(
        op.f("ix_taskboard_project_task_query_index_tenant_id"),
        table_name="taskboard_project_task_query_index",
    )


def downgrade() -> None:
    op.create_index(
        op.f("ix_taskboard_project_task_query_index_tenant_id"),
        "taskboard_project_task_query_index",
        ["tenant_id"],
    )
    op.create_index(
        op.f("ix_taskboard_project_snapshot_tenant_id"),
        "taskboard_project_snapshot",
        ["tenant_id"],
    )
    op.drop_constraint(
        "uq_taskboard_ptqi_tenant_task",
        "taskboard_project_task_query_index",
        type_="unique",
    )
    op.drop_constraint(
        "uq_taskboard_snapshot_tenant_project",
        "taskboard_project_snapshot",
        type_="unique",
    )
    op.alter_column(
        "taskboard_project_task_query_index",
        "project_version",
        existing_type=sa.BigInteger(),
        nullable=False,
    )
    op.alter_column(
        "taskboard_project_snapshot",
        "version",
        existing_type=sa.BigInteger(),
        nullable=False,
    )
