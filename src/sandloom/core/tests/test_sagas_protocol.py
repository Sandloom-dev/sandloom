"""The saga step protocol end to end (ADR-0008 §6), through ``saga_harness``.

One test per row of the §6 failure table, plus the happy path and the row
lock. Every command call goes through the real durable command log (the
providers are harness fakes registered as command contracts).
"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import func, select

import sandloom.core.sql_alchemy.saga_store as store
from sandloom.core.module_api import ContractCallError, ContractCallInProgress
from sandloom.core.sagas import runtime as saga_runtime
from sandloom.core.sagas import sweep as saga_sweep
from sandloom.core.sagas.outcomes import Outcome, classify_exception
from sandloom.core.sql_alchemy.models.outbox import OutboxMessage
from sandloom.core.tenant_context import MissingTenantError
from sandloom.core.testing.fixtures import *  # noqa: F403 - saga_harness + DB fixtures
from sandloom.core.testing.infra import has_serial_writers, skip_unless_db_feature
from sandloom.core.tests.saga_fixtures import (
    DurableLedger,
    Ledger,
    command_records,
    committed_effects,
    create_effect_tables,
    durable_balance,
    enroll_input,
    enroll_saga,
    install_fakes,
    step_status,
)
from sandloom.core.unit_of_work import db_session

ENROLL = enroll_saga()
#: How long a racer waits for the other (seconds): a lost race fails, never hangs.
RACE_WAIT = 30.0


def _ledger(saga_harness: Any) -> Ledger:
    ledger = Ledger()
    install_fakes(saga_harness, ledger)
    return ledger


async def test_happy_path_runs_every_step_once_with_derived_keys(saga_harness) -> None:
    ledger = _ledger(saga_harness)

    run = await saga_harness.run(ENROLL, input=enroll_input(price=30))

    assert run.status == "completed"
    assert run.calls == ["charge:do", "grant_access:do", "notify:do"]
    run.assert_keys_derived()
    assert ledger.balance == 70
    assert len(ledger.mails) == 1
    assert run.results["charge"] == 70
    assert run.results["grant_access"]["balance"] == 70
    assert run.step_row("charge")["status"] == "succeeded"
    assert run.step_row("charge")["operation_key"] == (
        f"saga:{ENROLL.saga_type}:{run.saga_id}:charge:do"
    )
    # every transition published its next nudge through the outbox
    assert run.transitions == ["advanced", "advanced", "advanced"]


async def test_start_publishes_the_first_nudge_in_the_callers_transaction(
    saga_harness, db_engine: Any
) -> None:
    _ledger(saga_harness)
    handle = await saga_harness.start(ENROLL, saga_id="s-1", input=enroll_input())
    # saga_type is known once the harness registered ENROLL (by start above).
    channel = f"{ENROLL.saga_type.split('.')[0]}.saga_advance.v1"
    assert handle.created and handle.status == "running" and handle.step == "charge"
    async with db_engine.connect() as conn:
        rows = (
            await conn.execute(
                select(func.count())
                .select_from(OutboxMessage)
                .where(OutboxMessage.channel == channel)
            )
        ).scalar_one()
    assert rows == 1


async def test_crash_before_the_call_rolls_back_and_the_redrive_runs_the_step(
    saga_harness,
) -> None:
    ledger = _ledger(saga_harness)
    saga_harness.crash_before("charge")

    run = await saga_harness.run(ENROLL, input=enroll_input())

    assert run.crashes == 1
    assert run.status == "completed"
    assert len(saga_harness.fake_calls[f"{'sgbilling.credits.v1'}.spend"]) == 1
    assert ledger.balance == 70


CRASH_POINTS = ("before_the_call", "after_the_effect", "after_the_commit")


def _one_delivery() -> Any:
    """``stop_when`` that lets ``drive`` make exactly one delivery."""
    seen: list[int] = []

    def stop(row: Any) -> bool:
        seen.append(row.version)
        return len(seen) > 1

    return stop


@pytest.mark.parametrize("crash_point", CRASH_POINTS)
async def test_a_crash_at_any_point_of_a_step_converges_without_reapplying_it(
    saga_harness, db_engine: Any, crash_point: str
) -> None:
    """G-SAGA-07 and G-CMD-01 as one law per crash point, on every database.

    The provider's effect (a row, :class:`DurableLedger`), its dedupe record
    and the step's state are read as committed right after the crash, then
    the saga is driven to the end: the step's effect is applied exactly once.

    After the effect the two databases differ in HOW, never in the outcome,
    and the branch follows the database's fact (``serial_writers``), not its
    name. Where the provider commits on its own (PostgreSQL), the effect and
    the record survive the crash and the redrive replays the same key from
    the command log (the body never runs again). On a serial-writer database
    the provider's unit joins the transition's transaction (G-UOW-09): a
    provider commit independent of the caller cannot happen there, so instead
    the crash loses the effect, the record and the step's state together and
    the redrive runs the step once.

    A crash INSIDE the provider (research §2's list) is no point of its own:
    on a serial-writer database the provider's work rolls back with the
    transition, as ``after_the_effect`` does there; on PostgreSQL a provider
    that dies before its own COMMIT leaves nothing but the marker, as
    ``before_the_call`` does (G-CMD-04 covers the killed provider itself).
    For a provider elsewhere (RPC, another instance) see
    ``test_sagas_recovery.py``'s ``elsewhere`` tests."""
    await create_effect_tables(db_engine)
    serial = has_serial_writers(db_engine)
    ledger = DurableLedger()
    install_fakes(saga_harness, ledger)
    spend = "sgbilling.credits.v1.spend"
    if crash_point == "before_the_call":
        saga_harness.crash_before("charge")
    elif crash_point == "after_the_effect":
        saga_harness.crash_after("charge")
    reg = saga_harness.register(ENROLL)
    handle = await saga_harness.start(
        ENROLL, saga_id=uuid.uuid4(), input=enroll_input(price=30)
    )
    key = f"saga:{ENROLL.saga_type}:{handle.saga_id}:charge:do"
    before = await saga_harness.instance(reg, handle.saga_id)

    first = await saga_harness.drive(ENROLL, handle.saga_id, stop_when=_one_delivery())
    if crash_point == "after_the_commit":
        # the transition committed, then the process died before the nudge
        # was acknowledged: the same nudge comes again
        assert first.crashes == 0
        redelivered = await saga_harness.deliver(reg, before, before.version)
        assert redelivered == saga_runtime.NOOP_STALE
    else:
        assert first.crashes == 1
    at_crash = (
        await committed_effects(db_engine, key),
        await command_records(db_engine, spend, key),
        await step_status(db_engine, key),
    )
    if crash_point == "before_the_call":
        # nothing ran; the marker commits in its own unit where units are
        # independent, and with the (lost) transition on a serial writer
        assert at_crash == ([], 0, None if serial else "started")
    elif crash_point == "after_the_commit":
        assert at_crash == ([30], 1, "succeeded")
    elif serial:
        # all or nothing: the effect, its record and the step's state are lost
        assert at_crash == ([], 0, None)
    else:
        # the provider committed on its own; the step's state did not
        assert at_crash == ([30], 1, "started")

    rest = await saga_harness.drive(ENROLL, handle.saga_id)

    assert rest.status == "completed"
    assert await committed_effects(db_engine, key) == [30]
    assert await command_records(db_engine, spend, key) == 1
    assert await step_status(db_engine, key) == "succeeded"
    assert await durable_balance(db_engine, handle.saga_id) == 70
    assert rest.results["charge"] == 70
    # a provider on the transition's own instance never needs a marked one
    assert saga_runtime.MARKED not in first.transitions + rest.transitions
    run_calls, run_keys = first.calls + rest.calls, first.keys + rest.keys
    executions = len(saga_harness.fake_calls[spend])
    if crash_point == "after_the_commit":
        assert run_calls == ["charge:do", "grant_access:do", "notify:do"]
        assert executions == 1
    elif crash_point == "before_the_call":
        assert run_calls[:2] == ["charge:do", "charge:do"]
        assert executions == 1
        assert ledger.balance == 70
    elif not serial:
        # re-called with the SAME key: the command log replayed the first result
        assert first.crashes + rest.crashes == 1
        assert run_calls[:2] == ["charge:do", "charge:do"]
        assert run_keys[0] == run_keys[1]
        assert executions == 1
        assert ledger.balance == 70
    else:
        # re-called with the same key: the first execution left nothing, so
        # the body ran again and only this run committed (the in-memory
        # ledger is not transactional and still holds the lost first run)
        assert first.crashes + rest.crashes == 1
        assert run_calls[:2] == ["charge:do", "charge:do"]
        assert run_keys[0] == run_keys[1]
        assert executions == 2


async def test_committed_transition_redelivered_is_a_no_op(saga_harness) -> None:
    """Ambiguous COMMIT, committed side: the old nudge comes again."""
    _ledger(saga_harness)
    handle = await saga_harness.start(ENROLL, saga_id="amb-1", input=enroll_input())
    reg = saga_harness.register(ENROLL)
    first = await saga_harness.instance(reg, handle.saga_id)

    assert await saga_harness.deliver(reg, first, 0) == saga_runtime.ADVANCED
    # the COMMIT succeeded but the delivery is retried: stale version
    assert await saga_harness.deliver(reg, first, 0) == saga_runtime.NOOP_STALE

    run = await saga_harness.drive(ENROLL, handle.saga_id)
    assert run.status == "completed"
    assert run.calls == ["grant_access:do", "notify:do"]


async def test_duplicate_deliveries_never_run_a_step_twice(saga_harness) -> None:
    ledger = _ledger(saga_harness)
    saga_harness.deliver_twice()

    run = await saga_harness.run(ENROLL, input=enroll_input())

    assert run.status == "completed"
    assert run.calls == ["charge:do", "grant_access:do", "notify:do"]
    assert saga_runtime.NOOP_STALE in run.transitions
    assert ledger.balance == 70


async def test_provider_in_flight_is_transient_and_retried(saga_harness) -> None:
    ledger = _ledger(saga_harness)
    saga_harness.fail_step("charge", exception=ContractCallInProgress("busy"))

    run = await saga_harness.run(ENROLL, input=enroll_input())

    assert run.status == "completed"
    assert run.calls[:2] == ["charge:do", "charge:do"]
    assert saga_runtime.RETRY_SCHEDULED in run.transitions
    assert run.step_row("charge")["attempts"] == 2
    assert ledger.balance == 70


async def test_a_step_with_no_tenant_bound_parks_at_once(saga_harness) -> None:
    """``MissingTenantError`` is a wiring error (``tenant_required``): the saga
    parks on the first attempt, it is not retried until its deadline."""
    _ledger(saga_harness)
    saga_harness.fail_step(
        "charge", times=100, exception=MissingTenantError("no tenant bound")
    )

    run = await saga_harness.run(ENROLL, input=enroll_input())

    assert run.status == "parked"
    assert run.park_reason == "misconfigured"
    assert run.instance.last_error["code"] == "tenant_required"
    assert run.calls == ["charge:do"]
    assert run.step_row("charge")["attempts"] == 1


@pytest.mark.parametrize(("is_prod", "level"), [(False, "INFO"), (True, "WARNING")])
def test_a_missing_sweep_lease_logs_at_info_outside_prod(
    saga_harness, monkeypatch, caplog, is_prod: bool, level: str
) -> None:
    def _no_store(_core: Any) -> Any:
        raise RuntimeError("no lease instance")

    monkeypatch.setattr(saga_sweep, "beat_lease_store", _no_store)
    sweeper = saga_sweep.SagaSweeper(saga_harness.runtime)
    sweeper.runtime = SimpleNamespace(settings=SimpleNamespace(is_prod=is_prod))  # type: ignore[assignment]

    with caplog.at_level("INFO", logger="sandloom.sagas.sweep"):
        assert sweeper._lease("default") is None

    [record] = [r for r in caplog.records if "without a lease" in r.getMessage()]
    assert record.levelname == level


async def test_a_remote_step_with_no_tenant_parks_at_once(saga_harness) -> None:
    """Over RPC the provider's ``MissingTenantError`` is a ``400 tenant_required``
    (``ContractCallError`` at the caller): the same wiring error, parked at once."""
    _ledger(saga_harness)
    saga_harness.fail_step(
        "charge",
        times=100,
        exception=ContractCallError(
            "the call ran with no tenant bound",
            status_code=400,
            code="tenant_required",
        ),
    )

    run = await saga_harness.run(ENROLL, input=enroll_input())

    assert run.status == "parked"
    assert run.park_reason == "misconfigured"
    assert run.calls == ["charge:do"]


def test_a_400_with_another_code_stays_a_refusal() -> None:
    """Only the ``tenant_required`` code is promoted, not every 400."""
    refused = classify_exception(ContractCallError("no", status_code=400, code="x"))

    assert refused.outcome is Outcome.REFUSED


def test_missing_tenant_error_classifies_as_misconfigured() -> None:
    outcome = classify_exception(MissingTenantError("no tenant bound"))

    assert outcome.outcome is Outcome.MISCONFIGURED
    assert outcome.code == "tenant_required"
    # another RuntimeError stays transient: only this error type is promoted
    assert classify_exception(RuntimeError("bug")).outcome is Outcome.TRANSIENT


# The claim's own FOR UPDATE SKIP LOCKED while another worker holds the row:
# a database without skip_locked (SQLite) claims by compare-and-set instead.
@skip_unless_db_feature("skip_locked")
async def test_a_locked_instance_is_skipped_not_waited_for(saga_harness) -> None:
    """``FOR UPDATE SKIP LOCKED``: another worker owns the transition."""
    _ledger(saga_harness)
    handle = await saga_harness.start(ENROLL, saga_id="lock-1", input=enroll_input())
    holding = asyncio.Event()
    release = asyncio.Event()

    async def hold() -> None:
        async with db_session() as session:
            await store.lock_instance(
                session, handle.instance_id, tenant=store.ANY_TENANT, skip_locked=False
            )
            holding.set()
            await asyncio.wait_for(release.wait(), RACE_WAIT)

    holder = asyncio.create_task(hold())
    await asyncio.wait_for(holding.wait(), RACE_WAIT)
    try:
        async with db_session() as session:
            result = await saga_harness.runtime.advance(
                session, handle.instance_id, 0, tenant=None
            )
        assert result == saga_runtime.NOOP_LOCKED
    finally:
        release.set()
        await holder


async def test_unknown_definition_parks_instead_of_crashing(
    saga_harness, db_engine: Any
) -> None:
    _ledger(saga_harness)
    handle = await saga_harness.start(ENROLL, saga_id="unk-1", input=enroll_input())
    saga_harness.runtime.registry = saga_runtime.SagaRegistry([])
    async with db_session() as session:
        result = await saga_harness.runtime.advance(
            session, handle.instance_id, 0, tenant=None
        )
    assert result == saga_runtime.PARKED
    reg = saga_harness.register(ENROLL)
    row = await saga_harness.instance(reg, handle.saga_id)
    assert row.status == "parked" and row.park_reason == "unknown_definition"


async def test_malformed_nudge_is_poison(saga_harness) -> None:
    import pytest

    from sandloom.core.eventing.delivery import PoisonEventError

    with pytest.raises(PoisonEventError):
        saga_runtime.parse_nudge({"id": "x", "payload": {"instance_id": "nope"}})
    instance_id, version, tenant = saga_runtime.parse_nudge(
        {"payload": {"instance_id": str(uuid.UUID(int=3)), "expected_version": 2}}
    )
    assert (instance_id.int, version, tenant) == (3, 2, None)


async def test_future_saga_version_defers_until_deadline_then_parks_with_database(
    saga_harness, monkeypatch
) -> None:
    """During a rolling deploy, an older replica receiving a nudge for a newer
    version of a known saga defers without parking until deadline_at; once past
    deadline_at it parks and audits against the saga's own database."""
    _ledger(saga_harness)
    v1_reg = saga_harness.register(ENROLL)
    handle = await saga_harness.start(ENROLL, saga_id="future-1", input=enroll_input())

    from datetime import timedelta

    from sqlalchemy import update

    from sandloom.core.sql_alchemy.models.saga import SagaInstance

    async with db_session() as session:
        await session.execute(
            update(SagaInstance)
            .where(SagaInstance.id == handle.instance_id)
            .values(definition_version=v1_reg.version + 1)
        )

    audited_dbs: list[str | None] = []
    orig_audit_parked = saga_runtime._audit_parked

    def spy_audit_parked(row, reason, step, database):
        audited_dbs.append(database)
        orig_audit_parked(row, reason, step, database)

    monkeypatch.setattr(saga_runtime, "_audit_parked", spy_audit_parked)

    # Before deadline: defer without mutating/parking.
    async with db_session() as session:
        res = await saga_harness.runtime.advance(
            session, handle.instance_id, 0, tenant=None
        )
    assert res == saga_runtime.NOOP_EARLY
    row = await saga_harness.instance(v1_reg, handle.saga_id)
    assert row.status == "running"
    assert row.version == 0
    assert audited_dbs == []

    # After deadline: park and audit using the saga's database.
    saga_harness.clock.advance(ENROLL.deadline + timedelta(seconds=1))
    async with db_session() as session:
        res = await saga_harness.runtime.advance(
            session, handle.instance_id, 0, tenant=None
        )
    assert res == saga_runtime.PARKED
    row = await saga_harness.instance(v1_reg, handle.saga_id)
    assert row.status == "parked" and row.park_reason == "unknown_definition"
    assert audited_dbs == [v1_reg.database]


async def test_sweeper_handles_none_beat_lease_store_without_unbound_reason(
    saga_harness, monkeypatch
) -> None:
    from sandloom.core.sagas import sweep as saga_sweep

    monkeypatch.setattr(saga_sweep, "beat_lease_store", lambda _core: None)
    sweeper = saga_sweep.SagaSweeper(saga_harness.runtime)
    assert sweeper._lease("default") is None


async def test_live_and_expired_saga_leases(saga_harness) -> None:
    """A live lease blocks another worker (NOOP_LOCKED); an expired lease is
    reclaimed safely with a fresh token, and the stale owner's CAS write is
    rejected."""
    from datetime import timedelta

    _ledger(saga_harness)
    reg = saga_harness.register(ENROLL)
    handle = await saga_harness.start(ENROLL, saga_id="lease-1", input=enroll_input())
    now = saga_harness.clock.now
    stale_token = uuid.uuid4()
    fresh_token = uuid.uuid4()

    async with db_session() as session:
        assert await store.claim_instance_lease(
            session,
            handle.instance_id,
            expected_version=0,
            claim_token=stale_token,
            claimed_until=now + timedelta(seconds=30),
            now=now,
        )
        # Competing claim while lease is live fails.
        assert not await store.claim_instance_lease(
            session,
            handle.instance_id,
            expected_version=0,
            claim_token=fresh_token,
            claimed_until=now + timedelta(seconds=60),
            now=now,
        )

    # advance() observes the live lease and skips without waiting.
    row = await saga_harness.instance(reg, handle.saga_id)
    assert await saga_harness.deliver(reg, row, 0) == saga_runtime.NOOP_LOCKED

    # Once expired, a new worker reclaims with a fresh token.
    later = now + timedelta(seconds=31)
    saga_harness.clock.advance(timedelta(seconds=31))
    async with db_session() as session:
        assert await store.claim_instance_lease(
            session,
            handle.instance_id,
            expected_version=0,
            claim_token=fresh_token,
            claimed_until=later + timedelta(seconds=30),
            now=later,
        )
        # Stale worker cannot release or CAS-update the new owner's row.
        assert not await store.release_instance_lease(
            session, handle.instance_id, claim_token=stale_token
        )
        current = await store.lock_instance(
            session, handle.instance_id, tenant=store.ANY_TENANT, skip_locked=False
        )
        assert current is not None and current.claim_token == fresh_token
        current.version = 1
        current.claimed_until = None
        current.claim_token = None
        assert not await store.update_instance_if_claimed(
            session, current, expected_version=0, claim_token=stale_token
        )
        # Fresh owner releases cleanly and advance completes.
        assert await store.release_instance_lease(
            session, handle.instance_id, claim_token=fresh_token
        )

    run = await saga_harness.drive(ENROLL, handle.saga_id)
    assert run.status == "completed"
    assert run.instance.claimed_until is None
    assert run.instance.claim_token is None


async def test_leased_advance_excludes_live_lease_from_due_sweep(saga_harness) -> None:
    """An active instance holding a live lease is not claimed by the sweep,
    and becomes eligible again once its lease expires."""
    from datetime import timedelta

    _ledger(saga_harness)
    handle = await saga_harness.start(ENROLL, saga_id="lease-due", input=enroll_input())
    now = saga_harness.clock.now
    swept_before = now - timedelta(seconds=5)
    token = uuid.uuid4()

    async with db_session() as session:
        assert await store.claim_instance_lease(
            session,
            handle.instance_id,
            expected_version=0,
            claim_token=token,
            claimed_until=now + timedelta(seconds=30),
            now=now,
        )

    async with db_session() as session:
        due = await store.due_candidates(
            session, now=now, swept_before=swept_before, limit=50
        )
        assert handle.instance_id not in {d.id for d in due}

    expired_at = now + timedelta(seconds=31)
    async with db_session() as session:
        due_after = await store.due_candidates(
            session,
            now=expired_at,
            swept_before=expired_at - timedelta(seconds=5),
            limit=50,
        )
        assert handle.instance_id in {d.id for d in due_after}


def test_core_migration_0016_sqlite_smoke_and_models_match(tmp_path: Any) -> None:
    """Apply migration 0016 on SQLite over the pre-0016 model tables (with
    outbox_messages untouched) and confirm upgrade + downgrade succeed cleanly."""
    import importlib.util
    from pathlib import Path

    import sqlalchemy as sa
    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext

    from sandloom.core.sql_alchemy.models.audit import AuditLogEntry
    from sandloom.core.sql_alchemy.models.lease import InfraLease
    from sandloom.core.sql_alchemy.models.outbox import OutboxMessage
    from sandloom.core.sql_alchemy.models.saga import SagaInstance

    # Verify model metadata matches contract (and NO new outbox index).
    saga_indexes = {ix.name for ix in SagaInstance.__table__.indexes}  # type: ignore[attr-defined]
    assert {
        "ix_saga_instances_due",
        "ix_saga_instances_deadline",
        "ix_saga_instances_step_deadline",
        "ix_saga_instances_compensation_deadline",
    } <= saga_indexes
    assert {"claimed_until", "claim_token"} <= {
        c.name
        for c in SagaInstance.__table__.columns  # type: ignore[attr-defined]
    }
    audit_indexes = {ix.name for ix in AuditLogEntry.__table__.indexes}  # type: ignore[attr-defined]
    assert {"ix_audit_log_occurred_at_id", "ix_audit_log_action_pattern"} <= (
        audit_indexes
    )
    lease_indexes = {ix.name for ix in InfraLease.__table__.indexes}  # type: ignore[attr-defined]
    assert "ix_infra_lease_fence" in lease_indexes
    outbox_indexes = {ix.name for ix in OutboxMessage.__table__.indexes}  # type: ignore[attr-defined]
    assert outbox_indexes == {
        "ix_outbox_messages_relay",
        "ix_outbox_messages_dead",
        "ix_outbox_messages_delivered",
    }

    # Verify migration upgrade + downgrade on SQLite without errors.
    mig_path = (
        Path(__file__).resolve().parents[4]
        / "migrations/core/versions/0016_saga_lease_and_indexes.py"
    )
    spec = importlib.util.spec_from_file_location("mig_0016", mig_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.revision == "0016_saga_lease_and_indexes"
    assert mod.down_revision == "0015_infra_atomic_store"

    engine = sa.create_engine(f"sqlite:///{tmp_path / 'm0016.db'}")
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "CREATE TABLE saga_instances ("
                "id CHAR(32) PRIMARY KEY, status VARCHAR(20) NOT NULL, "
                "deadline_at DATETIME NOT NULL, step_deadline_at DATETIME, "
                "compensation_deadline_at DATETIME)"
            )
            conn.exec_driver_sql(
                "CREATE TABLE audit_log ("
                "id CHAR(32) PRIMARY KEY, occurred_at DATETIME NOT NULL, "
                "action VARCHAR(200) NOT NULL)"
            )
            conn.exec_driver_sql(
                "CREATE TABLE infra_lease ("
                "name VARCHAR(255) PRIMARY KEY, fence BIGINT NOT NULL)"
            )
            ctx = MigrationContext.configure(conn)
            op = Operations(ctx)
            mod.op = op
            mod.upgrade()
            insp = sa.inspect(conn)
            assert {"claimed_until", "claim_token"} <= {
                c["name"] for c in insp.get_columns("saga_instances")
            }
            assert {
                "ix_saga_instances_deadline",
                "ix_saga_instances_step_deadline",
                "ix_saga_instances_compensation_deadline",
            } <= {i["name"] for i in insp.get_indexes("saga_instances")}
            audit_ix = {i["name"] for i in insp.get_indexes("audit_log")}
            assert "ix_audit_log_occurred_at_id" in audit_ix
            assert "ix_audit_log_action_pattern" not in audit_ix
            assert "ix_infra_lease_fence" in {
                i["name"] for i in insp.get_indexes("infra_lease")
            }
            mod.downgrade()
            insp_after = sa.inspect(conn)
            assert not (
                {"claimed_until", "claim_token"}
                & {c["name"] for c in insp_after.get_columns("saga_instances")}
            )
            assert "ix_infra_lease_fence" not in {
                i["name"] for i in insp_after.get_indexes("infra_lease")
            }
            assert "ix_audit_log_occurred_at_id" not in {
                i["name"] for i in insp_after.get_indexes("audit_log")
            }
    finally:
        engine.dispose()
