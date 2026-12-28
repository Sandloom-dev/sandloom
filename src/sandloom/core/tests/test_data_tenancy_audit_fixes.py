"""Regression tests for audit-fix-data-tenancy findings."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Iterator, Mapping
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import (
    Column,
    Integer,
    MetaData,
    Table,
    Text,
    create_engine,
    delete,
    inspect,
    select,
    text,
    union_all,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.util import greenlet_spawn

import sandloom.core.migrations.migrations as _migrations
import sandloom.core.projections.tokens as _tokens
import sandloom.core.sql_alchemy.read_only_policy as _ro
import sandloom.core.sql_alchemy.reconnect as _reconnect
import sandloom.core.sql_alchemy.tenant_rls as _rls
import sandloom.core.sql_alchemy.write_admission as _wa
from sandloom.core.orm import Base, TenantScoped
from sandloom.core.sql_alchemy.models import HttpIdempotencyRecord
from sandloom.core.tenant import guard_hooks as _gh
from sandloom.core.tenant import model as _tmodel
from sandloom.core.tenant_context import (
    MissingTenantError,
    UnsafeTenantOperationError,
    bind_tenant,
)
from sandloom.core.unit_of_work.effects import UnitOfWorkRequiredError


class _EvilUUID(uuid.UUID):
    """UUID subclass whose __eq__ claims to equal every UUID."""

    def __eq__(self, other: object) -> bool:
        return True

    def __hash__(self) -> int:
        return super().__hash__()


class _CustomMapping(Mapping[str, Any]):
    """Read-only Mapping that is not a dict subclass."""

    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data

    def __getitem__(self, key: str) -> Any:
        return self._data[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)


class _AuditBase(DeclarativeBase):
    pass


class _AuditTenantRow(TenantScoped, _AuditBase):
    __tablename__ = "audit_fix_tenant_row"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)


# --------------------------------------------------------------------------- #
# Finding 1: _verify_column_load fail-closed when unbound + UUID stamp checks
# --------------------------------------------------------------------------- #
def test_verify_column_load_fails_closed_when_tenant_unbound() -> None:
    tenant = uuid.uuid4()
    stmt = select(_AuditTenantRow)
    refreshed = SimpleNamespace(class_=_AuditTenantRow, info={_tmodel._STAMP: tenant})
    state = SimpleNamespace(
        load_options=SimpleNamespace(_refresh_state=refreshed),
        statement=stmt,
    )
    with pytest.raises(MissingTenantError):
        _gh._verify_column_load(state)
    assert _tmodel._approval_of(stmt) is None

    # Also fail closed with MissingTenantError when both stamp and tid are None.
    refreshed_no_stamp = SimpleNamespace(class_=_AuditTenantRow, info={})
    state_no_stamp = SimpleNamespace(
        load_options=SimpleNamespace(_refresh_state=refreshed_no_stamp),
        statement=select(_AuditTenantRow),
    )
    with pytest.raises(MissingTenantError):
        _gh._verify_column_load(state_no_stamp)


def test_verify_column_load_rejects_evil_uuid_subclass_and_accepts_plain() -> None:
    tenant = uuid.uuid4()
    other = uuid.uuid4()
    evil_stamp = _EvilUUID(int=other.int)

    bad_stmt = select(_AuditTenantRow)
    bad_state = SimpleNamespace(
        load_options=SimpleNamespace(
            _refresh_state=SimpleNamespace(
                class_=_AuditTenantRow, info={_tmodel._STAMP: evil_stamp}
            )
        ),
        statement=bad_stmt,
    )
    with bind_tenant(tenant), pytest.raises(UnsafeTenantOperationError):
        _gh._verify_column_load(bad_state)
    assert _tmodel._approval_of(bad_stmt) is None

    good_stmt = select(_AuditTenantRow)
    good_state = SimpleNamespace(
        load_options=SimpleNamespace(
            _refresh_state=SimpleNamespace(
                class_=_AuditTenantRow, info={_tmodel._STAMP: tenant}
            )
        ),
        statement=good_stmt,
    )
    with bind_tenant(tenant):
        _gh._verify_column_load(good_state)
    assert _tmodel._approval_of(good_stmt) == _tmodel._TRUSTED


def test_stamp_loaded_and_refreshed_normalize_uuid_subclass() -> None:
    class _DriverUUID(uuid.UUID):
        pass

    raw = _DriverUUID(int=uuid.uuid4().int)
    state_loaded = SimpleNamespace(dict={"tenant_id": raw}, info={})
    _gh._stamp_loaded(state_loaded, object())
    assert type(state_loaded.info[_tmodel._STAMP]) is uuid.UUID
    assert state_loaded.info[_tmodel._STAMP].int == raw.int

    state_refreshed = SimpleNamespace(dict={"tenant_id": raw}, info={})
    _gh._stamp_refreshed(state_refreshed, object(), ["tenant_id"])
    assert type(state_refreshed.info[_tmodel._STAMP]) is uuid.UUID
    assert state_refreshed.info[_tmodel._STAMP].int == raw.int


# --------------------------------------------------------------------------- #
# Finding 2: write_admission paren-depth / SELECT INTO classification
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("sql", "is_write"),
    [
        ("(SELECT 1) UNION SELECT a INTO tbl FROM x", True),
        ("((SELECT 1)) UNION SELECT a INTO tbl FROM x", True),
        ("(SELECT 1) UNION (SELECT a INTO tbl FROM x)", True),
        ("((SELECT 1) UNION (SELECT a INTO tbl FROM x))", True),
        ("(SELECT 1)) UNION SELECT 2", True),
        ("(SELECT 1", True),
        ("(SELECT 1) UNION SELECT 2", False),
        ("(SELECT 1) UNION (SELECT 2)", False),
        ("WITH c AS (SELECT 1) SELECT * FROM c", False),
        ("WITH c AS (SELECT 1) SELECT a INTO tbl FROM c", True),
        ("(WITH c AS (SELECT 1) SELECT * FROM c)", True),
        ("(BEGIN)", True),
    ],
)
def test_classify_sql_paren_balance_and_into(sql: str, is_write: bool) -> None:
    assert _wa.classify_sql(sql) is is_write


# --------------------------------------------------------------------------- #
# Finding 4: Mapping checks and _is_bound_tenant in guard_hooks
# --------------------------------------------------------------------------- #
def test_params_override_tenant_accepts_non_dict_mapping() -> None:
    assert _gh._params_override_tenant(
        _CustomMapping({_tmodel.TENANT_CRITERIA_PARAM: uuid.uuid4()})
    )
    assert _gh._params_override_tenant(
        [_CustomMapping({f"{_tmodel.TENANT_CRITERIA_PARAM}1": uuid.uuid4()})]
    )
    assert not _gh._params_override_tenant(_CustomMapping({"id": 1}))


def test_mutation_keys_accepts_non_dict_mapping() -> None:
    state = SimpleNamespace(
        statement=SimpleNamespace(
            _values={},
            _ordered_values=(),
            _multi_values=[[_CustomMapping({"name": "x"})]],
        ),
        parameters=[_CustomMapping({"tenant_id": uuid.uuid4()})],
    )
    keys = _gh._mutation_keys(state)
    assert "tenant_id" in keys
    assert "name" in keys


def test_identity_lookup_rejects_evil_uuid_subclass_stamp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant = uuid.uuid4()
    other = uuid.uuid4()
    instance = _AuditTenantRow(id=1, name="x", tenant_id=other)
    inspect(instance).info[_tmodel._STAMP] = _EvilUUID(int=other.int)

    monkeypatch.setattr(_gh, "_original_identity_lookup", None)
    orig_method = _gh.Session._identity_lookup
    try:
        monkeypatch.setattr(
            _gh.Session, "_identity_lookup", lambda self, mapper, *a, **kw: instance
        )
        _gh._install_identity_map_guard()
        with bind_tenant(tenant):
            assert _gh.Session._identity_lookup(None, None) is None  # type: ignore[arg-type]
        inspect(instance).info[_tmodel._STAMP] = tenant
        with bind_tenant(tenant):
            assert _gh.Session._identity_lookup(None, None) is instance  # type: ignore[arg-type]
    finally:
        _gh.Session._identity_lookup = orig_method  # type: ignore[method-assign]
        _gh._original_identity_lookup = None


# --------------------------------------------------------------------------- #
# Finding 5: read_only_policy do_execute_no_params allows plain SELECTs
# --------------------------------------------------------------------------- #
def test_read_only_no_params_allows_plain_select_and_refuses_others() -> None:
    called: list[str] = []

    def original(cursor: Any, statement: Any, context: Any = None) -> str:
        called.append(str(statement))
        return "ok"

    wrapped = _ro._wrap_no_params(original)
    tbl = Table("ro_items", MetaData(), Column("id", Integer))

    def ctx(stmt: Any, read_only: bool = True) -> Any:
        compiled = SimpleNamespace(statement=stmt) if stmt is not None else None
        return SimpleNamespace(
            compiled=compiled,
            execution_options={_ro.READ_ONLY_OPTION: read_only},
        )

    assert wrapped(None, "SELECT 1", ctx(select(1))) == "ok"
    assert wrapped(None, "SELECT id FROM ro_items", ctx(select(tbl.c.id))) == "ok"
    assert (
        wrapped(
            None, "SELECT 1 UNION ALL SELECT 2", ctx(union_all(select(1), select(2)))
        )
        == "ok"
    )
    assert len(called) == 3

    for bad_stmt in (
        text("SELECT 1"),
        select(tbl.c.id).with_for_update(),
        delete(tbl),
        None,
    ):
        with pytest.raises(_ro.ReadOnlySessionError):
            wrapped(None, "BAD", ctx(bad_stmt))
    assert len(called) == 3

    # Non-read-only execution passes through unchanged.
    assert (
        wrapped(None, "DELETE FROM ro_items", ctx(delete(tbl), read_only=False)) == "ok"
    )


# --------------------------------------------------------------------------- #
# Finding 6: tenant_rls._statement_tables includes schema
# --------------------------------------------------------------------------- #
def test_statement_tables_includes_explicit_and_translated_schema() -> None:
    md = MetaData()
    unscoped_outbox = Table("outbox_messages", md, Column("id", Integer))
    schematized_outbox = Table(
        "outbox_messages", md, Column("id", Integer), schema="evil"
    )

    c_plain = select(unscoped_outbox).compile(dialect=postgresql.dialect())
    assert _rls._statement_tables(SimpleNamespace(compiled=c_plain)) == {
        "outbox_messages"
    }

    c_evil = select(schematized_outbox).compile(dialect=postgresql.dialect())
    evil_tables = _rls._statement_tables(SimpleNamespace(compiled=c_evil))
    assert evil_tables == {"evil.outbox_messages"}
    assert evil_tables is not None and not (evil_tables <= _rls.NON_TENANT_TABLES)

    c_translated = select(unscoped_outbox).compile(
        dialect=postgresql.dialect(), schema_translate_map={None: "other"}
    )
    translated_tables = _rls._statement_tables(SimpleNamespace(compiled=c_translated))
    assert translated_tables == {"other.outbox_messages"}
    assert translated_tables is not None and not (
        translated_tables <= _rls.NON_TENANT_TABLES
    )


# --------------------------------------------------------------------------- #
# Finding 7: _owner_checks not clobbered + ClosedKernelSession commit/rollback
# --------------------------------------------------------------------------- #
def test_install_write_admission_does_not_clobber_owner_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    added = [
        name
        for name in (*_wa._GUARDED_METHODS, "_connection_for_bind")
        if name not in _wa.KernelSession.__dict__
    ]
    monkeypatch.setattr(_wa, "_owner_checks", True)
    monkeypatch.setattr(_wa.settings, "db_session_owner_checks", False)
    engine = create_engine("sqlite:///:memory:")
    try:
        _wa.install_write_admission(engine)
        assert _wa._owner_checks is True
    finally:
        engine.dispose()
        for name in added:
            if name in _wa.KernelSession.__dict__:
                delattr(_wa.KernelSession, name)


@pytest.mark.parametrize("method", ["commit", "rollback"])
def test_closed_kernel_session_refuses_commit_and_rollback(method: str) -> None:
    session = _wa.ClosedKernelSession()
    with pytest.raises(UnitOfWorkRequiredError, match="SANDLOOM-R002"):
        getattr(session, method)()


# --------------------------------------------------------------------------- #
# Finding 8: tokens.read_token verifies HMAC before decoding/parsing JSON
# --------------------------------------------------------------------------- #
def test_read_token_verifies_hmac_before_decoding_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant = uuid.uuid4()
    keys = {"k1": "secret-1", "k2": "secret-2"}
    token = _tokens.issue_token(
        [("p", {"id": 1}, "v", 1, 1)], tenant_id=tenant, keys=keys
    )
    assert token is not None
    version, body, sig = token.split(".")

    def _boom(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("body must not be decoded/parsed before HMAC verification")

    monkeypatch.setattr(_tokens, "_unb64", _boom)
    monkeypatch.setattr(_tokens.json, "loads", _boom)

    assert (
        _tokens.read_token(
            f"{version}.{body}.{sig[:-2]}xx", tenant_id=tenant, keys=keys
        )
        is None
    )
    assert (
        _tokens.read_token(f"{version}.not-json.bad-sig", tenant_id=tenant, keys=keys)
        is None
    )
    assert _tokens.read_token(token, tenant_id=tenant, keys={}) is None


def test_read_token_rejects_mismatched_kid_inside_signed_body() -> None:
    tenant = uuid.uuid4()
    payload = {
        "k": "k1",
        "t": int(_tokens.time.time()),
        "n": str(tenant),
        "e": [["p", "d", "v", "a", 1]],
    }
    body = _tokens._b64(json.dumps(payload, separators=(",", ":")).encode())
    # Signed with k2's secret while claiming kid == k1.
    sig = _tokens._signature("secret-2", body)
    forged = f"{_tokens._VERSION}.{body}.{sig}"
    assert (
        _tokens.read_token(
            forged, tenant_id=tenant, keys={"k1": "secret-1", "k2": "secret-2"}
        )
        is None
    )


# --------------------------------------------------------------------------- #
# Finding 9: ReconnectBackoff stale success must not reset newer _failures
# --------------------------------------------------------------------------- #
async def test_stale_connect_does_not_reset_newer_failure() -> None:
    gate = _reconnect.ReconnectBackoff(base=0.1, cap=1.0, wait_timeout=1.0)
    stale_started = asyncio.Event()
    release_stale = asyncio.Event()

    async def slow_connect() -> str:
        stale_started.set()
        await release_stale.wait()
        return "stale-conn"

    slow_dialect = SimpleNamespace(connect=lambda: _reconnect.await_(slow_connect()))
    task = asyncio.create_task(greenlet_spawn(gate.connect, slow_dialect, None, [], {}))
    await asyncio.wait_for(stale_started.wait(), 1.0)

    # A failure happens while the unguarded connect is still in flight.
    gate.invalidated(None, None, ConnectionResetError("dropped"))
    assert gate._failures == 1
    next_probe = gate._next_probe

    # The stale connect finishes; it must NOT clear the newer failure.
    release_stale.set()
    assert await task == "stale-conn"
    assert gate._failures == 1
    assert gate._next_probe == next_probe


async def test_guarded_probe_does_not_reset_intervening_invalidation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(_reconnect.asyncio, "sleep", no_sleep)
    gate = _reconnect.ReconnectBackoff(base=0.01, cap=0.1, wait_timeout=1.0)
    gate.invalidated(None, None, None)
    assert gate._failures == 1

    def connect_with_intervening_invalidation() -> str:
        gate.invalidated(None, None, None)
        return "conn"

    assert (
        await greenlet_spawn(
            gate.connect,
            SimpleNamespace(connect=connect_with_intervening_invalidation),
            None,
            [],
            {},
        )
        == "conn"
    )
    assert gate._failures == 2

    # A clean guarded probe resets back to 0.
    assert (
        await greenlet_spawn(
            gate.connect, SimpleNamespace(connect=lambda: "ok"), None, [], {}
        )
        == "ok"
    )
    assert gate._failures == 0
    assert gate._next_probe == 0.0


# --------------------------------------------------------------------------- #
# Finding 10: ensure_core_infra_tables includes HttpIdempotencyRecord
# --------------------------------------------------------------------------- #
def test_ensure_core_infra_tables_includes_http_idempotency_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_tables: list[Any] = []
    real_create_all = Base.metadata.create_all

    def spy_create_all(*args: Any, **kwargs: Any) -> None:
        seen_tables.extend(kwargs.get("tables") or ())
        real_create_all(*args, **kwargs)

    monkeypatch.setattr(Base.metadata, "create_all", spy_create_all)
    _migrations.ensure_core_infra_tables("sqlite:///:memory:", dry_run=False)
    assert HttpIdempotencyRecord.__table__ in seen_tables
    assert len(seen_tables) == 5
