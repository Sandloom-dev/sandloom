"""Every S3 failure reaches the caller as the contract's error (spec 9),
opening the client and presigning included, with no backend text."""

from __future__ import annotations

from typing import Any

import pytest
from botocore.exceptions import NoCredentialsError, NoRegionError
from sandloom_s3 import S3ObjectStore

from sandloom.driverkit import PermissionDenied, TooLarge, Unavailable


def _store() -> S3ObjectStore:
    return S3ObjectStore(name="default", driver="s3", options={"bucket": "b"})


def _no_client(self: S3ObjectStore) -> Any:
    raise NoRegionError()


@pytest.mark.asyncio
async def test_a_client_the_sdk_cannot_create_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(S3ObjectStore, "_connect", _no_client)
    store = _store()
    with pytest.raises(Unavailable) as refused:
        await store.aopen()
    assert "NoRegionError" in str(refused.value)
    with pytest.raises(Unavailable):
        await store.put("a/b.txt", b"x")
    with pytest.raises(Unavailable):
        await store.url("a/b.txt")
    health = await store.health()
    assert health.status == "fail"
    assert health.details == {"error": "NoRegionError"}


class _Unsigned:
    def generate_presigned_url(self, *_args: Any, **_kwargs: Any) -> str:
        raise NoCredentialsError()


@pytest.mark.asyncio
async def test_a_url_the_sdk_cannot_sign_is_permission_denied() -> None:
    store = _store()
    store._client = _Unsigned()
    with pytest.raises(PermissionDenied, match="NoCredentialsError"):
        await store.url("a/b.txt")


class _FakeBody:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload
        self.read_sizes: list[int | None] = []
        self.closed = False

    def read(self, amt: int | None = None) -> bytes:
        self.read_sizes.append(amt)
        return self._payload if amt is None else self._payload[:amt]

    def close(self) -> None:
        self.closed = True


class _FakeGetClient:
    def __init__(self, result: dict[str, Any]) -> None:
        self._result = result

    def get_object(self, **_kwargs: Any) -> dict[str, Any]:
        return self._result


@pytest.mark.asyncio
async def test_get_handles_missing_content_length_and_reads_bounded() -> None:
    # Within limit without ContentLength succeeds and reads at most limit + 1.
    body_ok = _FakeBody(b"hello")
    store = S3ObjectStore(
        name="default",
        driver="s3",
        options={"bucket": "b", "max_upload_size_bytes": 5},
    )
    store._client = _FakeGetClient({"Body": body_ok})
    assert await store.get("a/b.txt") == b"hello"
    assert body_ok.read_sizes == [6]
    assert body_ok.closed is True

    # Missing/lying ContentLength with oversized payload stops at limit + 1.
    body_big = _FakeBody(b"0123456789")
    store._client = _FakeGetClient({"Body": body_big, "ContentLength": 1})
    with pytest.raises(TooLarge, match="5 bytes"):
        await store.get("a/b.txt")
    assert body_big.read_sizes == [6]
    assert body_big.closed is True
