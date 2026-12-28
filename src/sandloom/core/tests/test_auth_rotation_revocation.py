"""JWT key rotation (kid / previous secrets), required ``iat``, framework-wide
token revocation, and the auth-related settings validation."""

from __future__ import annotations

import asyncio
import math
import time
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import jwt
import pytest
from fastapi import Depends, FastAPI
from pydantic import ValidationError
from starlette.testclient import TestClient

from sandloom.core.auth import bearer, marks, revocation, tokens
from sandloom.core.config.settings import Settings, settings
from sandloom.core.testing import InMemoryAtomicStore
from sandloom.core.testing.auth import mint_test_token

_STRONG = "9f3b7c1e5a2d4f6b8c0e1a3d5f7b9c2e4a6d8f0b1c3e5a7d9f2b4c6e8a0d1f3b"
_STRONG_2 = "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b"
_BASE_ENV = {
    "DATABASE_URL": "postgresql+asyncpg://u:p@h:5432/d",
    "INFRA": {
        "cache": {"default": {"url": "redis://h:6379/0"}},
        "taskqueue": {"default": {"broker": "redis://h:6379/1"}},
    },
}


def _settings(**env: Any) -> Settings:
    return Settings(_env_file=None, **{**_BASE_ENV, **env})  # type: ignore[call-arg]


class _MemoryCache(InMemoryAtomicStore):
    """The security store (``InMemoryAtomicStore``) counting its reads."""

    def __init__(self, *, broken: bool = False) -> None:
        super().__init__(broken=broken)
        self.gets = 0

    async def get(self, key: str) -> str | None:
        self.gets += 1
        return await super().get(key)

    async def get_many(self, keys: list[str]) -> list[str | None]:
        """One round trip (like Redis MGET): counted as a single get."""
        self.gets += 1
        self._check()
        return [self.store.get(k) for k in keys]


class _InterleavingCache(_MemoryCache):
    """Yields to the event loop after every read: forces read/write races."""

    async def get(self, key: str) -> str | None:
        value = await super().get(key)
        await asyncio.sleep(0)
        return value


@pytest.fixture
def mem_cache(monkeypatch: pytest.MonkeyPatch) -> _MemoryCache:
    import sandloom.core.infra.access as access

    fake = _MemoryCache()
    monkeypatch.setattr(access, "atomic_store", lambda role="security": fake)
    return fake


def _token(sub: str, *, iat_offset: int = 0, **extra: Any) -> str:
    now = datetime.now(UTC) + timedelta(seconds=iat_offset)
    # The kernel test authority vouches for the claims (a test composition
    # only; ADR-0014 sealed mint).
    return mint_test_token({"sub": sub, "token_type": "access", "iat": now, **extra})


# --------------------------------------------------------------------------- #
# S1 — key rotation + required iat
# --------------------------------------------------------------------------- #
def test_kid_is_stamped_and_previous_secret_still_verifies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "jwt_kid", "k1")
    old_token = tokens.create_access_token({"sub": "u", "token_type": "access"})
    assert jwt.get_unverified_header(old_token)["kid"] == "k1"

    # Rotate: new secret + kid; the old secret moves to JWT_PREVIOUS_SECRETS.
    old_secret = settings.jwt_secret
    monkeypatch.setattr(settings, "jwt_secret", _STRONG)
    monkeypatch.setattr(settings, "jwt_kid", "k2")
    monkeypatch.setattr(settings, "jwt_previous_secrets", [old_secret])
    claims = tokens.decode_token(old_token)
    assert claims is not None and claims["sub"] == "u"

    new_token = tokens.create_access_token({"sub": "v", "token_type": "access"})
    assert jwt.get_unverified_header(new_token)["kid"] == "k2"
    assert tokens.decode_token(new_token) is not None

    # Retiring the previous secret ends the old token's validity.
    monkeypatch.setattr(settings, "jwt_previous_secrets", [])
    assert tokens.decode_token(old_token) is None


def test_current_kid_is_verified_with_current_secret_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A token claiming the CURRENT kid but signed with a retired key fails."""
    monkeypatch.setattr(settings, "jwt_kid", "k2")
    monkeypatch.setattr(settings, "jwt_previous_secrets", [_STRONG_2])
    now = int(time.time())
    forged = jwt.encode(
        {"sub": "u", "token_type": "access", "iat": now, "exp": now + 60},
        _STRONG_2,
        algorithm=settings.jwt_algorithm,
        headers={"kid": "k2"},
    )
    assert tokens.decode_token(forged) is None
    # Without the kid (or an unknown one) the previous secret is tried.
    legacy = jwt.encode(
        {"sub": "u", "token_type": "access", "iat": now, "exp": now + 60},
        _STRONG_2,
        algorithm=settings.jwt_algorithm,
    )
    assert tokens.decode_token(legacy) is not None


def test_unknown_secret_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "jwt_previous_secrets", [_STRONG_2])
    now = int(time.time())
    foreign = jwt.encode(
        {"sub": "u", "iat": now, "exp": now + 60},
        "a-completely-different-secret-0123456789",
        algorithm=settings.jwt_algorithm,
    )
    assert tokens.decode_token(foreign) is None


def test_decode_requires_iat() -> None:
    now = int(time.time())
    no_iat = jwt.encode(
        {"sub": "u", "token_type": "access", "exp": now + 60},
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    assert tokens.decode_token(no_iat) is None


def test_prod_previous_secrets_follow_jwt_secret_rules() -> None:
    with pytest.raises(ValidationError, match=r"JWT_PREVIOUS_SECRETS\[0\]"):
        _settings(
            ENVIRONMENT="prod",
            JWT_SECRET=_STRONG,
            JWT_PREVIOUS_SECRETS=["change_me_in_production_use_openssl_rand_hex_32"],
        )
    ok = _settings(
        ENVIRONMENT="prod",
        JWT_SECRET=_STRONG,
        JWT_PREVIOUS_SECRETS=[_STRONG_2],
        JWT_KID="2026-10",
    )
    assert ok.jwt_previous_secrets == [_STRONG_2]
    assert ok.jwt_kid == "2026-10"


def test_previous_secrets_must_not_contain_current() -> None:
    with pytest.raises(ValidationError, match="must not contain the current"):
        _settings(JWT_SECRET="x", JWT_PREVIOUS_SECRETS=["x"])


# --------------------------------------------------------------------------- #
# S7 — billing / 2FA production settings
# --------------------------------------------------------------------------- #
def test_the_kernel_settings_do_not_validate_billing() -> None:
    """B-C4: billing's PSP rules are its own settings' (sandloom_billing.config,
    G-BILLING-18 / G-RISK-07): a process without billing no longer refuses an
    explicit fake provider, and the kernel holds no ``billing_provider``."""
    cfg = _settings(ENVIRONMENT="prod", JWT_SECRET=_STRONG, BILLING_PROVIDER="fake")
    assert cfg.is_prod
    assert not hasattr(cfg, "billing_provider")
    demo = _settings(
        ENVIRONMENT="prod",
        JWT_SECRET=_STRONG,
        SANDLOOM_ACCEPTED_RISKS="billing.fake_psp_in_prod",
    )
    # a module's namespaced id passes the kernel's form check; the loader
    # decides it against billing's declaration (test_risk_namespaces)
    assert "billing.fake_psp_in_prod" in demo.sandloom_accepted_risks


def test_revocation_fail_closed_defaults_by_environment() -> None:
    assert _settings(JWT_SECRET="x").revocation_fail_closed is False
    assert _settings(ENVIRONMENT="prod", JWT_SECRET=_STRONG).revocation_fail_closed
    assert (
        _settings(
            ENVIRONMENT="prod", JWT_SECRET=_STRONG, AUTH_REVOCATION_FAIL_CLOSED="false"
        ).revocation_fail_closed
        is False
    )


# --------------------------------------------------------------------------- #
# S2/S3 — framework-wide revocation
# --------------------------------------------------------------------------- #
def _guarded_app() -> FastAPI:
    from sandloom.core.di import TenantScope
    from sandloom.shared.authz import Perm, require
    from sandloom.shared.guards.auth import get_current_user_id

    app = FastAPI()

    @app.get("/me")
    async def _me(user_id: UUID = Depends(get_current_user_id)) -> dict[str, str]:
        return {"id": str(user_id)}

    @app.get("/perm", dependencies=[Depends(require(Perm("x.read")))])
    async def _perm() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/tenant")
    async def _tenant(tenant: Any = TenantScope()) -> dict[str, str]:
        return {"tenant": str(tenant)}

    return app


async def test_revoked_token_is_rejected_by_every_framework_guard(
    mem_cache: _MemoryCache,
) -> None:
    uid = str(uuid.uuid4())
    tenant = str(uuid.uuid4())
    old = _token(uid, iat_offset=-30, permissions=["x.read"], tenant_ids=[tenant])
    client = TestClient(_guarded_app())
    auth = {"Authorization": f"Bearer {old}"}
    assert client.get("/me", headers=auth).status_code == 200
    assert client.get("/perm", headers=auth).status_code == 200
    assert client.get("/tenant", headers=auth).status_code == 200

    assert await revocation.revoke_user_tokens(uid) is True
    assert f"{marks.SUBJECT_KEY_PREFIX}{uid}" in mem_cache.store
    for path in ("/me", "/perm", "/tenant"):
        resp = client.get(path, headers=auth)
        assert resp.status_code == 401, path
    # A token minted after the revocation by an issuer that saw it (this
    # context revoked) is stamped past the mark — skew margin included — and
    # works (test_revocation_windows pins the precise rule).
    fresh = mint_test_token(
        {
            "sub": uid,
            "token_type": "access",
            "permissions": ["x.read"],
            "tenant_ids": [tenant],
        }
    )
    assert (
        client.get("/tenant", headers={"Authorization": f"Bearer {fresh}"}).status_code
        == 200
    )


async def test_revocation_lookup_runs_once_per_request(
    mem_cache: _MemoryCache,
) -> None:
    from sandloom.core.di import ensure_token_not_revoked

    request = SimpleNamespace(state=SimpleNamespace())
    claims = {"sub": "u1", "iat": int(time.time()), "jti": "j"}
    await ensure_token_not_revoked(request, claims)
    await ensure_token_not_revoked(request, claims)
    assert mem_cache.gets == 1


async def test_revocation_mark_never_moves_backwards(mem_cache: _MemoryCache) -> None:
    now = int(time.time())
    await revocation.revoke_user_tokens("u", valid_after=now)
    await revocation.revoke_user_tokens("u", valid_after=now - 100)
    # the lower, later revocation lands one microsecond past the stored mark
    # (above a token an issuer stamped past it), never below
    assert (
        marks._parse_mark_us(mem_cache.store[f"{marks.SUBJECT_KEY_PREFIX}u"])
        == marks._seconds_to_us(now) + 1
    )


async def test_concurrent_revocations_never_move_the_mark_backwards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """get->max->set raced: a concurrent LOWER mark must not overwrite a higher."""
    import sandloom.core.infra.access as access

    fake = _InterleavingCache()
    monkeypatch.setattr(access, "atomic_store", lambda role="security": fake)
    key = f"{marks.SUBJECT_KEY_PREFIX}race"
    now = int(time.time())
    for existing in (None, marks._format_mark(marks._seconds_to_us(now - 500))):
        if existing is None:
            fake.store.pop(key, None)
        else:
            fake.store[key] = existing
        results = await asyncio.gather(
            revocation.revoke_user_tokens("race", valid_after=now + 50),
            revocation.revoke_user_tokens("race", valid_after=now),
            revocation.revoke_user_tokens("race", valid_after=now - 100),
        )
        assert results == [True, True, True]
        highest = marks._seconds_to_us(now + 50)
        stored = marks._parse_mark_us(fake.store[key])
        assert stored is not None
        assert highest <= stored <= highest + 2, existing


async def test_revoke_on_commit_logs_failures_and_returns_the_mark(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Outside a UoW the scheduled revocation runs now; failures are logged."""
    from sandloom.core.di import revoke_user_tokens_on_commit

    calls: list[tuple[Any, float | None]] = []

    async def _fail(user_id: Any, mark_us: int, tail: str | None) -> str | None:
        calls.append((user_id, mark_us / 1_000_000))
        return None

    monkeypatch.setattr(revocation, "_write_revocation", _fail)
    monkeypatch.setattr(settings, "auth_revocation_retry_base_seconds", 0.0)
    with caplog.at_level("WARNING", logger="sandloom.core.auth.revocation"):
        mark = await revoke_user_tokens_on_commit("u-x", reason="test.reason")
    # retried, then deferred to the durable applier (logged with the reason)
    # (the di facade returns the precise mark rounded UP to whole seconds)
    assert len(calls) == settings.auth_revocation_write_attempts
    assert {uid for uid, _ in calls} == {"u-x"}
    precise = {v for _, v in calls}
    assert len(precise) == 1 and math.ceil(precise.pop() or 0) == mark
    assert "test.reason" in caplog.text


def test_bearer_claims_is_the_single_access_token_parser() -> None:
    request = SimpleNamespace(state=SimpleNamespace(), headers={})
    access = _token("u-b")
    refresh = tokens.create_access_token({"sub": "u-b", "token_type": "refresh"})
    request.headers = {"authorization": f"bearer   {access}  "}
    claims = bearer.bearer_claims(request)
    assert claims is not None and claims["sub"] == "u-b"
    for header in (f"Bearer {refresh}", "Bearer ", "Basic abc", ""):
        req = SimpleNamespace(
            state=SimpleNamespace(), headers={"authorization": header}
        )
        assert bearer.bearer_claims(req) is None, header


def test_idempotency_and_tenant_scope_ignore_non_access_bearers() -> None:
    """Idempotency identity/tenant and TenantScope share bearer_claims."""
    from starlette.requests import Request

    from sandloom.core.http import tenant_scope as tenant
    from sandloom.core.idempotency import fingerprint as idempotency_fingerprint

    tid = str(uuid.uuid4())
    refresh = mint_test_token({"sub": "u-r", "token_type": "refresh", "tenant_id": tid})
    access = _token("u-r", tenant_id=tid)

    def _req(token: str) -> Request:
        return Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/",
                "headers": [(b"authorization", f"Bearer  {token} ".encode())],
                "query_string": b"",
            }
        )

    assert idempotency_fingerprint._caller_identity(_req(access)) == "u:u-r"
    assert idempotency_fingerprint._tenant_identity(_req(access)) == f"t:{tid}"
    assert tenant._tenant_claims(_req(access))["sub"] == "u-r"
    # A refresh token is not a principal anywhere.
    assert idempotency_fingerprint._caller_identity(_req(refresh)).startswith("h:")
    assert idempotency_fingerprint._tenant_identity(_req(refresh)) == "t:none"
    assert tenant._tenant_claims(_req(refresh)) == {}


async def test_revocation_outage_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    import sandloom.core.infra.access as access

    broken = _MemoryCache(broken=True)
    monkeypatch.setattr(access, "atomic_store", lambda role="security": broken)
    token = _token(str(uuid.uuid4()))
    client = TestClient(_guarded_app())
    auth = {"Authorization": f"Bearer {token}"}

    monkeypatch.setattr(settings, "auth_revocation_fail_closed", True)
    resp = client.get("/me", headers=auth)
    assert resp.status_code == 503
    monkeypatch.setattr(settings, "auth_revocation_fail_closed", False)
    assert client.get("/me", headers=auth).status_code == 200
    # revoke itself never raises on an outage (reported via the return value).
    assert await revocation.revoke_user_tokens("u") is False


# --------------------------------------------------------------------------- #
# S5 — client IP via sandloom.core.di
# --------------------------------------------------------------------------- #
def test_idempotency_anonymous_identity_uses_real_client_ip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sandloom.core import di
    from sandloom.core.idempotency import fingerprint as idempotency_fingerprint

    monkeypatch.setattr(settings, "trust_proxy_headers", True)
    monkeypatch.setattr(settings, "trusted_proxy_ips", ["10.0.0.0/8"])
    request = SimpleNamespace(
        client=SimpleNamespace(host="10.0.0.5"),
        headers={"x-forwarded-for": "198.51.100.7, 10.0.0.9"},
        state=SimpleNamespace(),
    )
    assert di.get_client_ip(request) == "198.51.100.7"
    assert idempotency_fingerprint._caller_identity(request) == "anon:198.51.100.7"  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# Revocation mark TTL is independent of the WRITER's access-token lifetime
# --------------------------------------------------------------------------- #
class _TtlRecordingCache(_MemoryCache):
    def __init__(self) -> None:
        super().__init__()
        self.ttls: list[int | None] = []

    async def set_subject_state(
        self, key: str, value: str, *, ttl_seconds: int | None = None
    ) -> str:
        self.ttls.append(ttl_seconds)
        return await super().set_subject_state(key, value, ttl_seconds=ttl_seconds)


@pytest.fixture
def ttl_cache(monkeypatch: pytest.MonkeyPatch) -> _TtlRecordingCache:
    import sandloom.core.infra.access as access

    fake = _TtlRecordingCache()
    monkeypatch.setattr(access, "atomic_store", lambda role="security": fake)
    return fake


async def test_revocation_mark_outlives_other_services_tokens_by_default(
    monkeypatch: pytest.MonkeyPatch, ttl_cache: _TtlRecordingCache
) -> None:
    """A writer with a SHORT access TTL (tenancy, 5 min) must not write a mark
    that expires before tokens minted elsewhere (identity, 60 min) do — or a
    removed member's token is accepted again once the mark is gone."""
    monkeypatch.setattr(settings, "access_token_expire_minutes", 5)
    monkeypatch.setattr(settings, "auth_revocation_mark_ttl_seconds", None)
    assert await revocation.revoke_user_tokens(uuid.uuid4())
    ttl = ttl_cache.ttls[-1]
    assert ttl is not None and ttl >= 24 * 3600


async def test_revocation_mark_ttl_setting_is_honoured_but_never_too_short(
    monkeypatch: pytest.MonkeyPatch, ttl_cache: _TtlRecordingCache
) -> None:
    monkeypatch.setattr(settings, "access_token_expire_minutes", 15)
    monkeypatch.setattr(settings, "auth_revocation_mark_ttl_seconds", 7 * 24 * 3600)
    assert await revocation.revoke_user_tokens(uuid.uuid4())
    assert ttl_cache.ttls[-1] == 7 * 24 * 3600
    # Shorter than this process's own token lifetime: clamped up.
    monkeypatch.setattr(settings, "auth_revocation_mark_ttl_seconds", 60)
    assert await revocation.revoke_user_tokens(uuid.uuid4())
    # (+ the clock-skew margin: the mark itself is written that far ahead)
    margin = math.ceil(settings.auth_revocation_clock_skew_seconds)
    assert ttl_cache.ttls[-1] == 15 * 60 + 120 + margin


def test_revocation_mark_ttl_setting_parses() -> None:
    assert _settings(JWT_SECRET=_STRONG).auth_revocation_mark_ttl_seconds is None
    cfg = _settings(JWT_SECRET=_STRONG, AUTH_REVOCATION_MARK_TTL_SECONDS="172800")
    assert cfg.auth_revocation_mark_ttl_seconds == 172800
    with pytest.raises(ValidationError):
        _settings(JWT_SECRET=_STRONG, AUTH_REVOCATION_MARK_TTL_SECONDS="0")


# --------------------------------------------------------------------------- #
# Batched revoke_users_tokens_on_commit
# --------------------------------------------------------------------------- #
class _BatchedCountingStore(_MemoryCache):
    def __init__(self) -> None:
        super().__init__()
        self.get_many_calls: list[list[str]] = []
        self.set_many_calls: list[list[tuple[str, str]]] = []
        self.fail_next_set_many = False
        self.fail_set_many_always = False

    async def get_many(self, keys: list[str]) -> list[str | None]:
        self.get_many_calls.append(list(keys))
        return [await self.get(k) for k in keys]

    async def set_subject_states(
        self,
        items: list[tuple[str, str]],
        *,
        ttl_seconds: int | None = None,
    ) -> list[str]:
        self.set_many_calls.append(list(items))
        if self.fail_set_many_always:
            raise RuntimeError("store down")
        if self.fail_next_set_many:
            self.fail_next_set_many = False
            raise RuntimeError("transient blip")
        return [
            await self.set_subject_state(k, v, ttl_seconds=ttl_seconds)
            for k, v in items
        ]


def _core_event_bus() -> Any:
    from fastapi import FastAPI

    from sandloom.core.eventing.core_events import register_core_event_schemas
    from sandloom.core.eventing.memory_bus import InMemoryEventBus
    from sandloom.core.facade import CoreFacade
    from sandloom.core.schema.registry import InMemorySchemaRegistry

    registry = InMemorySchemaRegistry()
    core = CoreFacade(app=FastAPI())
    core.register_schema_registry(registry)
    register_core_event_schemas(core)
    return InMemoryEventBus(registry)


async def test_revoke_users_tokens_on_commit_batches_pre_and_post_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sandloom.core.infra.access as access
    from sandloom.core.auth.marks import RevocationUnavailableError, subject_key
    from sandloom.core.testing import recording_uow, run_on_commit
    from sandloom.core.unit_of_work.scope import _EVENT_BUS_KEY

    store = _BatchedCountingStore()
    bus = _core_event_bus()
    monkeypatch.setattr(access, "atomic_store", lambda role="security": store)
    monkeypatch.setattr(
        settings, "auth_revocation_retry_base_seconds", 0.0, raising=False
    )

    u1, u2, u3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    # Keep u3 blocked: batch revocation must never lift a block.
    store.store[subject_key(u3)] = "v1:blocked:100.000000"

    with recording_uow() as session:
        session.info[_EVENT_BUS_KEY] = bus
        # Empty input is a no-op.
        await revocation.revoke_users_tokens_on_commit(
            [], reason="empty", require_immediate=True
        )
        assert store.get_many_calls == []
        assert store.set_many_calls == []
        assert session.events == []

        # Deduplicates repeated user_ids, writes ONE batch pre-commit, emits
        # one outbox row per unique subject.
        mark = await revocation.revoke_users_tokens_on_commit(
            [u1, u2, u1, u3], reason="batch.test", require_immediate=True
        )
        assert mark > 0
        assert len(store.get_many_calls) == 1
        assert len(store.get_many_calls[0]) == 3
        assert len(store.set_many_calls) == 1
        # Only u1 and u2 are written; u3 stays blocked.
        assert {k for k, _ in store.set_many_calls[0]} == {
            subject_key(u1),
            subject_key(u2),
        }
        assert len(session.events) == 3
        assert {p["user_id"] for _, p, _ in session.events} == {
            str(u1),
            str(u2),
            str(u3),
        }
        assert {c for c, _, _ in session.events} == {"core.auth.tokens_revoked.v1"}
        assert store.store[subject_key(u3)] == "v1:blocked:100.000000"

        # Commit runs ONE post-commit batch re-mark.
        await run_on_commit(session)
        assert len(store.get_many_calls) == 2
        assert len(store.set_many_calls) == 2
        assert store.store[subject_key(u3)] == "v1:blocked:100.000000"

    # Fail-closed: if the pre-commit batch write fails, raise 503 error.
    store.fail_set_many_always = True
    with recording_uow() as session:
        session.info[_EVENT_BUS_KEY] = bus
        with pytest.raises(RevocationUnavailableError):
            await revocation.revoke_users_tokens_on_commit(
                [u1, u2], reason="batch.fail", require_immediate=True
            )
        assert session.events == []


async def test_revoke_users_tokens_on_commit_retries_and_defers_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sandloom.core.infra.access as access
    from sandloom.core.auth import marks
    from sandloom.core.testing import recording_uow, run_on_commit
    from sandloom.core.unit_of_work.scope import _EVENT_BUS_KEY

    store = _BatchedCountingStore()
    bus = _core_event_bus()
    monkeypatch.setattr(access, "atomic_store", lambda role="security": store)
    monkeypatch.setattr(settings, "auth_revocation_write_attempts", 2, raising=False)
    monkeypatch.setattr(
        settings, "auth_revocation_retry_base_seconds", 0.0, raising=False
    )

    u1, u2 = uuid.uuid4(), uuid.uuid4()
    store.fail_next_set_many = True
    with recording_uow() as session:
        session.info[_EVENT_BUS_KEY] = bus
        await revocation.revoke_users_tokens_on_commit(
            [u1, u2], reason="batch.retry", require_immediate=False
        )
        await run_on_commit(session)
    assert len(store.set_many_calls) == 2  # first failed, retry succeeded

    before_deferred = marks.revocation_metrics_snapshot()["deferred"]
    store.fail_set_many_always = True
    with recording_uow() as session:
        session.info[_EVENT_BUS_KEY] = bus
        await revocation.revoke_users_tokens_on_commit(
            [u1, u2], reason="batch.defer", require_immediate=False
        )
        await run_on_commit(session)
    assert marks.revocation_metrics_snapshot()["deferred"] == before_deferred + 2


async def test_revoke_users_tokens_on_commit_honours_write_revocation_patch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sandloom.core.testing import recording_uow, run_on_commit
    from sandloom.core.unit_of_work.scope import _EVENT_BUS_KEY

    seen: list[Any] = []
    bus = _core_event_bus()

    async def fake_write(user_id: Any, mark_us: int, tail: str | None) -> str | None:
        seen.append(user_id)
        return f"v1:after:{mark_us // 1_000_000}.{mark_us % 1_000_000:06d}"

    monkeypatch.setattr(revocation, "_write_revocation", fake_write)
    u1, u2 = uuid.uuid4(), uuid.uuid4()
    with recording_uow() as session:
        session.info[_EVENT_BUS_KEY] = bus
        await revocation.revoke_users_tokens_on_commit(
            [u1, u2, u1], reason="patched", require_immediate=True
        )
        assert seen == [u1, u2]
        await run_on_commit(session)
    assert seen == [u1, u2, u1, u2]
