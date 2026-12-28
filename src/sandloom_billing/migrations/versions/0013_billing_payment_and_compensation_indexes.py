"""billing: composite and partial indexes for payment states and open compensations

Revision ID: 0013_billing
Revises: 0012_billing
Create Date: 2026-12-28 15:00:00

- ``ix_billing_psp_payment_states_updated_intent`` on
  ``billing_psp_payment_states (updated_at DESC, psp_payment_intent_id)``:
  serves ``PlatformBillingService.payment_states()`` pagination without a
  full-table sort.
- ``ix_billing_intents_open_compensations`` on
  ``billing_operation_intents (followup_at) WHERE status IN ('pending',
  'revoked') AND psp_expired_at IS NULL AND (reconcile_error IS NOT NULL OR
  followup_at IS NOT NULL)``: serves ``reconciler_health._compensations()``
  (including rows flagged with ``reconcile_attempts = 0``, which
  ``ix_billing_intents_owed_expiry`` excludes). Rare and transient rows, so
  the index stays tiny.

On PostgreSQL both indexes are built and dropped ``CONCURRENTLY`` in an
autocommit block (no write lock on the tables) with the runner's
``lock_timeout`` lifted for the wait; a re-run drops an INVALID index of the
same name and builds it again, and is a no-op on a valid one. On other
dialects (SQLite) plain ``op.create_index`` / ``op.drop_index`` are used.
"""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager

import sqlalchemy as sa

from alembic import op

revision: str = "0013_billing"
down_revision: str | Sequence[str] | None = "0012_billing"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PAYMENT_STATES = "billing_psp_payment_states"
_PAYMENT_STATES_INDEX = "ix_billing_psp_payment_states_updated_intent"

_INTENTS = "billing_operation_intents"
_OPEN_COMPENSATIONS_INDEX = "ix_billing_intents_open_compensations"
_OPEN_COMPENSATIONS_WHERE = (
    "status IN ('pending', 'revoked') AND psp_expired_at IS NULL "
    "AND (reconcile_error IS NOT NULL OR followup_at IS NOT NULL)"
)


@contextmanager
def _no_lock_timeout() -> Iterator[None]:
    """A concurrent build or drop waits for every older snapshot of the database,
    and the runner's ``lock_timeout`` would cut that wait (leaving an INVALID
    index). The wait blocks no traffic: lift the timeout, put it back."""
    bind = op.get_bind()
    previous = bind.exec_driver_sql("SHOW lock_timeout").scalar()
    bind.exec_driver_sql("SET lock_timeout = 0")
    try:
        yield
    finally:
        bind.exec_driver_sql(f"SET lock_timeout = '{previous}'")


def _drop_if_invalid(name: str) -> None:
    """``IF NOT EXISTS`` skips an INVALID index a failed build left: drop it."""
    invalid = op.get_bind().exec_driver_sql(
        "SELECT 1 FROM pg_index WHERE indexrelid = to_regclass(%s) AND NOT indisvalid",
        (name,),
    )
    if invalid.first() is not None:
        op.execute(f"DROP INDEX CONCURRENTLY {name}")


def upgrade() -> None:
    """Upgrade schema."""
    if op.get_bind().dialect.name == "postgresql":
        with op.get_context().autocommit_block(), _no_lock_timeout():
            _drop_if_invalid(_PAYMENT_STATES_INDEX)
            op.execute(
                f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {_PAYMENT_STATES_INDEX} "
                f"ON {_PAYMENT_STATES} (updated_at DESC, psp_payment_intent_id)"
            )
            _drop_if_invalid(_OPEN_COMPENSATIONS_INDEX)
            op.execute(
                f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {_OPEN_COMPENSATIONS_INDEX} "
                f"ON {_INTENTS} (followup_at) "
                f"WHERE {_OPEN_COMPENSATIONS_WHERE}"
            )
    else:
        op.create_index(
            _PAYMENT_STATES_INDEX,
            _PAYMENT_STATES,
            [sa.desc("updated_at"), "psp_payment_intent_id"],
            unique=False,
        )
        op.create_index(
            _OPEN_COMPENSATIONS_INDEX,
            _INTENTS,
            ["followup_at"],
            unique=False,
            sqlite_where=sa.text(_OPEN_COMPENSATIONS_WHERE),
        )


def downgrade() -> None:
    """Downgrade schema."""
    if op.get_bind().dialect.name == "postgresql":
        with op.get_context().autocommit_block(), _no_lock_timeout():
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_OPEN_COMPENSATIONS_INDEX}")
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_PAYMENT_STATES_INDEX}")
    else:
        op.drop_index(_OPEN_COMPENSATIONS_INDEX, table_name=_INTENTS)
        op.drop_index(_PAYMENT_STATES_INDEX, table_name=_PAYMENT_STATES)
