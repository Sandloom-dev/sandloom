"""The ``sandloom.core.rpc`` package: its public re-exports and its patch guard.

The package re-exports only its public API; private helpers are reached
through their submodule (``from sandloom.core.rpc import wire``).
"""

from __future__ import annotations

import pytest

from sandloom.core import rpc
from sandloom.core.rpc import client, errors, proxy, readiness, server


def test_reexports_are_the_submodules_objects() -> None:
    assert rpc.RemoteServiceProxy is proxy.RemoteServiceProxy
    assert rpc.remote_service_proxy is proxy.remote_service_proxy
    assert rpc.RemoteServiceUnavailable is errors.RemoteServiceUnavailable
    assert rpc.RemoteServiceBadResponse is errors.RemoteServiceBadResponse
    assert rpc.check_rpc_transport is client.check_rpc_transport
    assert rpc.close_rpc_client is client.close_rpc_client
    assert rpc.check_remote_service_bindings is (
        readiness.check_remote_service_bindings
    )
    assert rpc.RpcFastPathMiddleware is server.RpcFastPathMiddleware
    assert rpc.rpc_router is server.rpc_router
    for name in rpc.__all__:
        assert getattr(rpc, name) is not None


def test_private_names_are_not_reexported() -> None:
    for name in ("_unpack", "_pack", "_rpc_client", "_remote_contracts"):
        assert not hasattr(rpc, name), name
    assert not hasattr(rpc, "rpc_idempotency_key")


def test_patching_a_looked_up_name_on_the_package_is_refused() -> None:
    # A public re-export: rebinding the package's copy would patch nothing.
    original = rpc.RemoteServiceProxy
    with pytest.raises(
        AttributeError, match=r"sandloom\.core\.rpc\.proxy\.RemoteServiceProxy"
    ):
        rpc.RemoteServiceProxy = object()  # type: ignore[assignment,misc]
    assert rpc.RemoteServiceProxy is original
    with pytest.raises(
        AttributeError, match=r"sandloom\.core\.rpc\.client\.close_rpc_client"
    ):
        rpc.close_rpc_client = object()  # type: ignore[assignment]
    # A submodule global the package does not even export is refused too.
    with pytest.raises(AttributeError, match=r"sandloom\.core\.rpc\.server\._unpack"):
        rpc._unpack = object()  # type: ignore[attr-defined]
    with pytest.raises(AttributeError, match=r"sandloom\.core\.rpc\.context\.time"):
        rpc.time = object()  # type: ignore[attr-defined]
    assert not hasattr(rpc, "_unpack")


def test_patching_where_the_name_is_looked_up_still_works(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(proxy, "_RPC_RETRY_DELAY_SECONDS", 0)
    assert proxy._RPC_RETRY_DELAY_SECONDS == 0
    # Names the package owns itself (and its submodules) stay settable.
    monkeypatch.setattr(
        rpc, "install_service_rpc_routes", rpc.install_service_rpc_routes
    )
    assert rpc.server is server


@pytest.mark.asyncio
async def test_remote_contract_cache_avoids_rolling_deploy_thrashing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Alternating hashes from N/N+1 replicas behind a load balancer must hit
    the per-hash LRU cache without re-fetching describe on every request."""
    cache = proxy._RemoteContractCache()
    monkeypatch.setattr(proxy, "_remote_contracts", cache)
    monkeypatch.setattr(proxy, "_describe_failed", proxy.OrderedDict())

    url = "http://provider.local"
    svc = "billing.v1"
    fetches: list[str] = []

    p = proxy.RemoteServiceProxy(
        service_name=svc,
        binding={"base_url": url, "service_id": "provider"},
        default_timeout_seconds=1.0,
    )

    async def fake_fetch(key, contract_hash):
        fetches.append(contract_hash)
        described = proxy._RemoteContract(hash=contract_hash, returns={}, methods={})
        proxy._cache_remote_contract(key[0], key[1], described)
        return described

    monkeypatch.setattr(p, "_fetch_remote_contract", fake_fetch)

    for h in ("hash-v1", "hash-v2", "hash-v1", "hash-v2", "hash-v1"):
        got = await p._remote_contract(h)
        assert got is not None and got.hash == h

    assert fetches == ["hash-v1", "hash-v2"]

    # Per-service LRU bound (4 hashes max) evicts the least recently used hash (hash-v2).
    for h in ("hash-v3", "hash-v4", "hash-v5"):
        await p._remote_contract(h)
    assert len(cache.versions) == proxy._MAX_CONTRACT_VERSIONS_PER_SERVICE
    assert (url, svc, "hash-v2") not in cache.versions
    assert (url, svc, "hash-v1") in cache.versions
    assert (url, svc, "hash-v5") in cache.versions

    # clear() empties both the latest map and per-hash LRU.
    cache.clear()
    assert not cache and not cache.versions
