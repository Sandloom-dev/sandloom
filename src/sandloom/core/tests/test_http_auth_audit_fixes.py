"""Regression tests for the http-auth audit fixes (audit-fix-http-auth)."""

from __future__ import annotations

import time
import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import jwt
import meteorjson
import pytest
from starlette.requests import Request
from starlette.testclient import TestClient

from sandloom.core.auth import recovery, tokens, verification
from sandloom.core.auth.claims_view import TEST_AUTHORITY, TEST_CPV
from sandloom.core.config.settings import settings
from sandloom.core.idempotency import cache_store, fingerprint, reservation
from sandloom.core.ingress import rate_limit
from sandloom.core.ingress.client_ip import client_ip_from_parts, is_trusted_proxy
from sandloom.core.testing import InMemoryAtomicStore, InMemoryCache

_SECRET = "9f3b7c1e5a2d4f6b8c0e1a3d5f7b9c2e4a6d8f0b1c3e5a7d9f2b4c6e8a0d1f3b"


def _make_request(
    *,
    headers: list[tuple[bytes, bytes]] | None = None,
    path: str = "/items",
    peer: str = "10.0.0.5",
) -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": path,
            "query_string": b"",
            "headers": headers or [],
            "client": (peer, 1234),
            "state": {},
        }
    )


# --------------------------------------------------------------------------- #
# 2. idempotency/fingerprint.py: do not trust unverified X-Tenant-Id
# --------------------------------------------------------------------------- #


def test_tenant_identity_ignores_spoofed_header_for_verified_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant_a = str(uuid.uuid4())
    tenant_b = str(uuid.uuid4())
    spoofed = str(uuid.uuid4())

    monkeypatch.setattr(fingerprint._tenant, "current_tenant_id_optional", lambda: None)
    monkeypatch.setattr(
        fingerprint._bearer,
        "bearer_claims",
        lambda _req: {"sub": "u1", "tenant_id": tenant_a, "tenant_ids": [tenant_a]},
    )
    req_spoofed = _make_request(headers=[(b"x-tenant-id", spoofed.encode())])
    req_clean = _make_request()
    assert fingerprint._tenant_identity(req_spoofed) == f"t:{tenant_a}"
    assert fingerprint._tenant_identity(req_clean) == f"t:{tenant_a}"

    # Multi-tenant token: an authorized X-Tenant-Id is honoured; an unauthorized
    # one cannot mint a new idempotency namespace.
    monkeypatch.setattr(
        fingerprint._bearer,
        "bearer_claims",
        lambda _req: {"sub": "u1", "tenant_ids": [tenant_a, tenant_b]},
    )
    req_b = _make_request(headers=[(b"x-tenant-id", tenant_b.upper().encode())])
    req_unauth = _make_request(headers=[(b"x-tenant-id", spoofed.encode())])
    assert fingerprint._tenant_identity(req_b) == f"t:{tenant_b}"
    assert fingerprint._tenant_identity(req_unauth) == "t:none"

    # Single granted tenant without tenant_id/org_id falls back to that tenant.
    monkeypatch.setattr(
        fingerprint._bearer,
        "bearer_claims",
        lambda _req: {"sub": "u1", "tenant_ids": [tenant_a]},
    )
    assert fingerprint._tenant_identity(req_unauth) == f"t:{tenant_a}"

    # Verified token with no tenant claims ignores arbitrary X-Tenant-Id.
    monkeypatch.setattr(
        fingerprint._bearer,
        "bearer_claims",
        lambda _req: {"sub": "u1"},
    )
    assert fingerprint._tenant_identity(req_unauth) == "t:none"


# --------------------------------------------------------------------------- #
# 3. idempotency/reservation.py: fail closed on missing/empty fp
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("record", "expected"),
    [
        ({"state": "succeeded", "response": {"status": 200}}, "mismatch"),
        ({"state": "succeeded", "fp": None, "response": {"status": 200}}, "mismatch"),
        ({"state": "succeeded", "fp": "", "response": {"status": 200}}, "mismatch"),
        ({"state": "pending"}, "in_progress"),
        ({"state": "pending", "fp": "other-fp"}, "mismatch"),
    ],
)
async def test_reserve_key_fails_closed_when_fingerprint_missing(
    monkeypatch: pytest.MonkeyPatch, record: dict[str, Any], expected: str
) -> None:
    store = InMemoryAtomicStore()
    await store.set("idem:k1", meteorjson.dumps(record).decode())
    monkeypatch.setattr(cache_store, "atomic_store", lambda _role: store)

    outcome, value = await reservation.reserve_key("idem:k1", "expected-fp", 60)
    assert outcome == expected
    assert value is None


# --------------------------------------------------------------------------- #
# 4. ingress/client_ip.py: IPv4-mapped IPv6 + no raw unparsed hop fallback
# --------------------------------------------------------------------------- #


def test_is_trusted_proxy_matches_ipv4_mapped_ipv6() -> None:
    assert is_trusted_proxy("::ffff:10.0.0.1", ["10.0.0.0/24"]) is True
    assert is_trusted_proxy("[::ffff:10.0.0.1]:443", ["10.0.0.0/24"]) is True
    assert is_trusted_proxy("10.0.0.1", ["::ffff:10.0.0.0/120"]) is True
    assert is_trusted_proxy("::ffff:203.0.113.7", ["10.0.0.0/24"]) is False
    # A broad IPv6 CIDR that is not in ::ffff:0:0/96 must not match plain IPv4.
    assert is_trusted_proxy("203.0.113.7", ["::/0"]) is False


def test_client_ip_normalizes_ipv4_mapped_and_rejects_unparsed_hops() -> None:
    # Trusted proxy arrives as IPv4-mapped IPv6; XFF client is canonicalized.
    assert (
        client_ip_from_parts(
            "::ffff:10.0.0.5",
            "6.6.6.6, ::ffff:203.0.113.7, ::ffff:10.0.0.9",
            trust_proxy_headers=True,
            trusted_proxy_ips=["10.0.0.0/24"],
            is_prod=True,
        )
        == "203.0.113.7"
    )
    # Unparsed hop fails closed to peer IP instead of injecting raw text into keys.
    assert (
        client_ip_from_parts(
            "10.0.0.5",
            "203.0.113.7, not-an-ip",
            trust_proxy_headers=True,
            trusted_proxy_ips=["10.0.0.0/24"],
            is_prod=True,
        )
        == "10.0.0.5"
    )
    # Dev mode with no allowlist also rejects unparsed hops.
    assert (
        client_ip_from_parts(
            "10.0.0.5",
            "evil:key:injection",
            trust_proxy_headers=True,
            trusted_proxy_ips=[],
            is_prod=False,
        )
        == "10.0.0.5"
    )
    # Dev mode with no allowlist normalizes valid IPv4-mapped IPv6 hops.
    assert (
        client_ip_from_parts(
            "10.0.0.5",
            "::ffff:203.0.113.7",
            trust_proxy_headers=True,
            trusted_proxy_ips=[],
            is_prod=False,
        )
        == "203.0.113.7"
    )


# --------------------------------------------------------------------------- #
# 5. ingress/rate_limit.py: segment-bounded exempt matching + period > 0
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("bad_period", [0, -1, -60])
@pytest.mark.asyncio
async def test_rate_limiter_refuses_non_positive_period(bad_period: int) -> None:
    with pytest.raises(ValueError, match="period"):
        rate_limit.rate_limiter(5, bad_period)
    with pytest.raises(ValueError, match="period"):
        rate_limit.GlobalRateLimitMiddleware(
            lambda *_a: None, requests=5, period=bad_period, exempt=("/health",)
        )
    with pytest.raises(ValueError, match="period"):
        await rate_limit._estimate_or_none("rate_limit:test", bad_period)


def test_global_rate_limit_exempt_uses_segment_boundaries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi import FastAPI

    app = FastAPI()

    @app.get("/{path:path}")
    async def catch_all(path: str) -> dict[str, str]:
        return {"path": path}

    app.add_middleware(
        rate_limit.GlobalRateLimitMiddleware,
        requests=1,
        period=60,
        exempt=("/health", "/metrics", "/_sandloom/"),
    )
    cache_obj = InMemoryCache()
    monkeypatch.setattr(rate_limit, "cache", lambda: cache_obj)
    monkeypatch.setattr(
        rate_limit,
        "settings",
        SimpleNamespace(
            is_prod=True,
            rate_limit_enabled=True,
            trust_proxy_headers=False,
            trusted_proxy_ips=[],
        ),
    )

    client = TestClient(app)
    # Exact and sub-segment matches are exempt.
    assert client.get("/health").status_code == 200
    assert client.get("/health/live").status_code == 200
    assert client.get("/metrics").status_code == 200
    assert client.get("/metrics/prometheus").status_code == 200
    assert client.get("/_sandloom/rpc").status_code == 200
    # Prefix collisions are NOT exempt and hit the rate limit.
    assert client.get("/metricsfoo").status_code == 200
    assert client.get("/metricsfoo").status_code == 429
    assert client.get("/healthcheck").status_code == 429
    assert client.get("/_sandloomfoo").status_code == 429


# --------------------------------------------------------------------------- #
# 8a. auth/tokens.py: preserve fractional iat/exp/nbf in verified-token cache
# --------------------------------------------------------------------------- #


def test_verified_token_cache_preserves_fractional_time_claims(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "jwt_algorithm", "HS256")
    monkeypatch.setattr(settings, "jwt_secret", _SECRET)
    monkeypatch.setattr(settings, "jwt_previous_secrets", [])
    monkeypatch.setattr(settings, "jwt_kid", None)
    monkeypatch.setattr(settings, "jwt_audience", None)
    monkeypatch.setattr(settings, "jwt_issuer", None)
    monkeypatch.setattr(settings, "jwt_leeway_seconds", 0)
    tokens._verified_tokens.clear()

    base = float(int(time.time()))
    token = jwt.encode(
        {
            "sub": str(uuid.uuid4()),
            "token_type": "access",
            "cpv": TEST_CPV,
            "claims_sources": [TEST_AUTHORITY],
            "iat": base + 0.1,
            "nbf": base + 0.1,
            "exp": base + 10.9,
        },
        _SECRET,
    )
    try:
        with patch("sandloom.core.auth.tokens.time.time", return_value=base + 0.2):
            assert tokens.decode_token(token) is not None
        # With int() truncation, exp would become base + 10.0 and wrongly expire here.
        with patch("sandloom.core.auth.tokens.time.time", return_value=base + 10.5):
            assert tokens.decode_token(token) is not None
        with patch("sandloom.core.auth.tokens.time.time", return_value=base + 10.95):
            assert tokens.decode_token(token) is None
    finally:
        tokens._verified_tokens.clear()


# --------------------------------------------------------------------------- #
# 8b. auth/verification.py: unhashable claims in memo_key must not 500
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_ensure_token_not_revoked_handles_unhashable_memo_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    async def _fake_live(_claims: dict[str, Any]) -> str:
        nonlocal calls
        calls += 1
        return verification.TOKEN_OK

    monkeypatch.setattr(verification, "_live_status", _fake_live)
    req = _make_request()
    claims = {"sub": ["u1"], "jti": {"id": 1}, "iat": 123}
    await verification.ensure_token_not_revoked(req, claims)
    await verification.ensure_token_not_revoked(req, claims)
    assert calls == 2


# --------------------------------------------------------------------------- #
# 8c. auth/recovery.py: ignore non-finite valid_after values
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_mark", ["nan", "inf", "-inf", float("inf"), float("nan")])
async def test_read_revocations_skips_non_finite_marks(bad_mark: Any) -> None:
    from datetime import UTC, datetime

    now = datetime.now(UTC)
    good_mark = now.timestamp()

    class _FakeOutbox:
        async def list_channel_since(
            self, *_args: Any, **_kwargs: Any
        ) -> list[dict[str, Any]]:
            return [
                {
                    "id": "1",
                    "emitted_at": now,
                    "payload": {"user_id": "u-bad", "valid_after": bad_mark},
                },
                {
                    "id": "2",
                    "emitted_at": now,
                    "payload": {"user_id": "u-good", "valid_after": good_mark},
                },
            ]

    marks, oldest = await recovery.read_revocations(None, _FakeOutbox(), since=now)
    assert marks == {"u-good": good_mark}
    assert oldest == now
