"""saga lease columns and core operational indexes

Adds:

1. ``saga_instances.claimed_until`` / ``saga_instances.claim_token`` so
   :meth:`sandloom.core.sagas.runtime.SagaRuntime.advance` can claim a saga
   instance in a short transaction, release ``FOR UPDATE`` and its database
   connection before durable-marker and step I/O, and re-lock + CAS-update by
   ``(id, version, claim_token)``;
2. partial indexes on ``saga_instances`` for ``deadline_at``,
   ``step_deadline_at`` and ``compensation_deadline_at`` (matching the sweep's
   active-instance deadline predicates);
3. ``audit_log`` composite index ``(occurred_at, id)`` for keyset pagination,
   plus a PostgreSQL ``varchar_pattern_ops`` index on ``action`` for prefix
   scans (guarded by dialect so SQLite skips it cleanly);
4. ``infra_lease`` index on ``fence``.

No index is added on ``outbox_messages``.

Revision ID: 0016_saga_lease_and_indexes
Revises: 0015_infra_atomic_store
Create Date: 2026-12-28 15:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0016_saga_lease_and_indexes"
down_revision: str | Sequence[str] | None = "0015_infra_atomic_store"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "saga_instances",
        sa.Column("claimed_until", sa.DateTime(), nullable=True),
    )
    op.add_column(
        "saga_instances",
        sa.Column("claim_token", sa.UUID(), nullable=True),
    )
    op.create_index(
        "ix_saga_instances_deadline",
        "saga_instances",
        ["deadline_at"],
        unique=False,
        postgresql_where=sa.text("status = 'running'"),
        sqlite_where=sa.text("status = 'running'"),
    )
    op.create_index(
        "ix_saga_instances_step_deadline",
        "saga_instances",
        ["step_deadline_at"],
        unique=False,
        postgresql_where=sa.text("status = 'running' AND step_deadline_at IS NOT NULL"),
        sqlite_where=sa.text("status = 'running' AND step_deadline_at IS NOT NULL"),
    )
    op.create_index(
        "ix_saga_instances_compensation_deadline",
        "saga_instances",
        ["compensation_deadline_at"],
        unique=False,
        postgresql_where=sa.text(
            "status = 'compensating' AND compensation_deadline_at IS NOT NULL"
        ),
        sqlite_where=sa.text(
            "status = 'compensating' AND compensation_deadline_at IS NOT NULL"
        ),
    )
    op.create_index(
        "ix_audit_log_occurred_at_id",
        "audit_log",
        ["occurred_at", "id"],
        unique=False,
    )
    if op.get_bind().dialect.name == "postgresql":
        op.create_index(
            "ix_audit_log_action_pattern",
            "audit_log",
            ["action"],
            unique=False,
            postgresql_ops={"action": "varchar_pattern_ops"},
        )
    op.create_index(
        "ix_infra_lease_fence",
        "infra_lease",
        ["fence"],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_infra_lease_fence", table_name="infra_lease")
    if op.get_bind().dialect.name == "postgresql":
        op.drop_index("ix_audit_log_action_pattern", table_name="audit_log")
    op.drop_index("ix_audit_log_occurred_at_id", table_name="audit_log")
    op.drop_index(
        "ix_saga_instances_compensation_deadline", table_name="saga_instances"
    )
    op.drop_index("ix_saga_instances_step_deadline", table_name="saga_instances")
    op.drop_index("ix_saga_instances_deadline", table_name="saga_instances")
    op.drop_column("saga_instances", "claim_token")
    op.drop_column("saga_instances", "claimed_until")
