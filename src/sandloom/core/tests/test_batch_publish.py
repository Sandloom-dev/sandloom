"""Batch publish API: ``EventTransport.publish_many`` and
``publish_event_batch`` (one broker round trip per batch, same envelopes).

* the default ``publish_many`` is an ordered loop that stops at the first
  failure and reports the confirmed prefix;
* the Redis driver's one-``MULTI``/``EXEC`` batch is tested in the package
  (``packages/sandloom-redis/tests/test_redis_eventbus_batch_publish.py``);
* the Streams bus builds exactly ``publish_event``'s envelopes, keeps the
  preflight / prevalidated checks, RETURNS failures and counts metrics per
  event; buses / transports without the batch API keep working.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from sandloom.core.eventing.bus_metrics import get_event_bus_metrics
from sandloom.core.eventing.envelope import EventEnvelope, OutboundEvent
from sandloom.core.eventing.memory_bus import InMemoryEventBus
from sandloom.core.eventing.memory_transport import MemoryTransport
from sandloom.core.eventing.streams_bus import StreamsEventBus
from sandloom.core.infra.errors import InvalidArgument, Unavailable
from sandloom.core.infra.ports.eventbus import PartialPublish
from sandloom.core.schema.registry import InMemorySchemaRegistry
from sandloom.core.tasks import relay
from sandloom.core.testing import reload_test_env
from sandloom.core.tests._pipelined_support import (
    CHANNEL,
    RecordingTransport,
    streams_bus,
)


@pytest.fixture(scope="module", autouse=True)
def _load_test_env() -> Iterator[None]:
    env_test = Path(__file__).resolve().parents[4] / ".env.test"
    saved = os.environ.copy()
    if env_test.exists():
        reload_test_env(env_test)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved)


# == transport ==================================================================
@pytest.mark.asyncio
async def test_default_publish_many_is_ordered_and_stops_at_first_failure() -> None:
    class _Flaky(MemoryTransport):
        async def publish(self, stream: str, envelope: EventEnvelope) -> str:
            if envelope["payload"]["n"] == 2:
                raise ConnectionError("down")
            return await super().publish(stream, envelope)

    t = _Flaky()
    items = [(CHANNEL, _env(str(i), i)) for i in range(4)]
    with pytest.raises(PartialPublish) as info:
        await t.publish_many(items)
    assert len(info.value.published) == 2
    assert isinstance(info.value.__cause__, ConnectionError)
    assert [env["id"] for _m, env in t._log[CHANNEL]] == ["0", "1"]


def _env(event_id: str, n: int = 0, channel: str = CHANNEL) -> EventEnvelope:
    return EventEnvelope(
        id=event_id,
        channel=channel,
        schema_version="v1",
        trace_id=None,
        emitted_at="2026-01-01T00:00:00+00:00",
        payload={"n": n},
    )


# == bus ========================================================================
@pytest.mark.asyncio
async def test_streams_batch_envelopes_match_publish_event() -> None:
    single, batched = RecordingTransport(), RecordingTransport()
    await streams_bus(single).publish_event(
        CHANNEL, {"n": 1}, "v1", event_id="e1", prevalidated=True
    )
    before = get_event_bus_metrics()["events_published"]
    res = await streams_bus(batched).publish_event_batch(
        [OutboundEvent(CHANNEL, {"n": 1}, "v1", "e1")], prevalidated=True
    )
    assert res.complete and res.published == 1
    assert get_event_bus_metrics()["events_published"] == before + 1
    a = single._log[CHANNEL][0][1]
    b = batched._log[CHANNEL][0][1]
    for key in ("id", "channel", "schema_version", "payload", "trace_id"):
        assert a[key] == b[key]
    assert batched.batches == [["e1"]]


@pytest.mark.asyncio
async def test_streams_batch_validation_failure_publishes_only_the_prefix() -> None:
    t = RecordingTransport()
    bus = streams_bus(t)
    failures = get_event_bus_metrics()["events_publish_failures"]
    res = await bus.publish_event_batch(
        [
            OutboundEvent(CHANNEL, {"n": 1}, "v1", "a"),
            OutboundEvent("Not A Channel!", {"n": 2}, "v1", "b"),  # rejected
            OutboundEvent(CHANNEL, {"n": 3}, "v1", "c"),
        ]
    )
    assert res.published == 1 and res.error is not None
    assert t.stream_ids() == ["a"]
    assert get_event_bus_metrics()["events_publish_failures"] == failures + 1


@pytest.mark.asyncio
async def test_streams_batch_transport_failure_is_returned_not_raised() -> None:
    t = RecordingTransport()
    t.fail_next = ConnectionError("reset")
    res = await streams_bus(t).publish_event_batch(
        [OutboundEvent(CHANNEL, {"n": i}, "v1", str(i)) for i in range(3)],
        prevalidated=True,
    )
    assert res.published == 0
    assert isinstance(res.error, PartialPublish)
    assert relay.is_broker_unavailable(res.error)  # cause chain is kept


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [None, [], ["only-one"], ["a", "b", "c", "d"]])
async def test_streams_bus_refuses_a_publish_many_with_another_count_of_ids(
    answer: Any,
) -> None:
    """A transport answering fewer (or other) ids than items proves nothing
    appended: the bus never reports success, so the relay retries the batch."""

    class _Lying(MemoryTransport):
        async def publish_many(self, items: Any) -> Any:
            return answer

    res = await StreamsEventBus(InMemorySchemaRegistry(), _Lying()).publish_event_batch(
        [OutboundEvent(CHANNEL, {"n": i}, "v1", str(i)) for i in range(3)],
        prevalidated=True,
    )
    assert res.published == 0 and not res.complete
    assert isinstance(res.error, PartialPublish)


@pytest.mark.asyncio
async def test_streams_bus_over_a_looping_transport_publishes_per_event() -> None:
    class _Looping(MemoryTransport):
        """No ``one_round_trip`` hint: ``publish_many`` is the looping default."""

        def __init__(self) -> None:
            super().__init__()
            self.published: list[str] = []

        async def publish(self, stream: str, envelope: EventEnvelope) -> str:
            self.published.append(str(envelope["id"]))
            return await super().publish(stream, envelope)

    looping = _Looping()
    bus = StreamsEventBus(InMemorySchemaRegistry(), looping)
    assert bus.native_batch_publish is False
    res = await bus.publish_event_batch(
        [OutboundEvent(CHANNEL, {"n": i}, "v1", str(i)) for i in range(3)],
        prevalidated=True,
    )
    assert res.complete and looping.published == ["0", "1", "2"]


@pytest.mark.asyncio
async def test_memory_bus_default_batch_is_sequential_and_delivers() -> None:
    bus = InMemoryEventBus(InMemorySchemaRegistry())
    got: list[str] = []

    async def handler(env: EventEnvelope) -> None:
        got.append(env["id"])

    await bus.subscribe(CHANNEL, handler)
    assert bus.native_batch_publish is False
    res = await bus.publish_event_batch(
        [OutboundEvent(CHANNEL, {"n": i}, "v1", str(i)) for i in range(3)],
        prevalidated=True,
    )
    await bus.drain()
    assert res.complete and sorted(got) == ["0", "1", "2"]


@pytest.mark.asyncio
async def test_streams_prometheus_publish_metrics_cover_single_and_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sandloom.core.eventing import bus_base as bus_base_mod
    from sandloom.core.eventing import streams_bus as streams_bus_mod

    increments = []
    for module in (bus_base_mod, streams_bus_mod):
        monkeypatch.setattr(
            module,
            "safe_inc",
            lambda name, labels=None: increments.append((name, labels)),
        )
    transport = RecordingTransport()
    bus = streams_bus(transport)
    await bus.publish_event(CHANNEL, {"n": 1}, event_id="one")
    result = await bus.publish_event_batch(
        [OutboundEvent(CHANNEL, {"n": n}, event_id=str(n)) for n in (2, 3)]
    )
    assert result.published == 2
    transport.fail_next = ConnectionError("broker unavailable")
    result = await bus.publish_event_batch(
        [OutboundEvent(CHANNEL, {"n": 4}, event_id="four")]
    )
    assert result.published == 0 and result.error is not None
    assert sum(name == "events_published_total" for name, _labels in increments) == 3
    assert (
        sum(name == "events_publish_failures_total" for name, _labels in increments)
        == 1
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("prevalidated", "size_checks"),
    [(False, 2), (True, 2), ("preflighted", 0)],
)
async def test_preflighted_events_skip_the_repeated_size_check(
    monkeypatch: pytest.MonkeyPatch, prevalidated: Any, size_checks: int
) -> None:
    """A payload THIS bus preflighted in its transaction (the UoW's own
    pending events) is not size-encoded again at dispatch; the relay's
    ``prevalidated=True`` keeps its transport-independent checks."""
    from sandloom.core.eventing.envelope import PREFLIGHTED

    assert PREFLIGHTED == "preflighted"
    seen: list[str] = []
    original = StreamsEventBus._enforce_payload_size

    def spy(channel: str, payload: dict[str, Any]) -> None:
        seen.append(channel)
        original(channel, payload)

    monkeypatch.setattr(StreamsEventBus, "_enforce_payload_size", staticmethod(spy))
    t = RecordingTransport()
    bus = streams_bus(t)
    assert bus.supports_preflighted is True
    await bus.publish_event(
        CHANNEL, {"n": 1}, "v1", event_id="one", prevalidated=prevalidated
    )
    res = await bus.publish_event_batch(
        [OutboundEvent(CHANNEL, {"n": 2}, "v1", "two")], prevalidated=prevalidated
    )
    assert res.complete
    assert t.stream_ids() == ["one", "two"]
    assert len(seen) == size_checks


# == broker availability classification =========================================
#
# The relay trusts the ``InfraError`` a driver mapped and names no client's
# error: what each Redis reply maps to (an outage that burns no attempt, a
# poison reply that does) is tested in the sandloom-redis package
# (``test_redis_relay_availability.py``), on the real client's parser.
class _ClientReply(Exception):
    """A stand-in for a client library's error reply (a raw, unmapped error)."""


def test_a_mapped_outage_does_not_burn_relay_attempts() -> None:
    mapped = Unavailable("publish: ResponseError", capability="eventbus")
    mapped.__cause__ = _ClientReply("LOADING the dataset is loading")
    assert relay.is_broker_unavailable(mapped)
    wrapped = RuntimeError("publish failed")
    wrapped.__cause__ = mapped
    assert relay.is_broker_unavailable(wrapped)


def test_a_poison_reply_still_burns_attempts() -> None:
    mapped = InvalidArgument("publish: ResponseError", capability="eventbus")
    mapped.__cause__ = _ClientReply("ERR value is not an integer or out of range")
    assert not relay.is_broker_unavailable(mapped)
    assert not relay.is_broker_unavailable(_ClientReply("LOADING-looking reply"))
    assert not relay.is_broker_unavailable(ValueError("LOADING-looking payload"))


# == publish_encoded / publish_many_encoded ====================================


class _EncodedTransport:
    """Minimal transport implementing native ``publish_encoded`` /
    ``publish_many_encoded``."""

    supported_features = frozenset({"durable"})
    performance_hints = {"publish_many": "one_round_trip"}

    def __init__(self) -> None:
        self.single_encoded: list[tuple[str, bytes]] = []
        self.batches_encoded: list[list[tuple[str, bytes]]] = []

    async def publish(self, stream: str, envelope: EventEnvelope) -> str:
        raise AssertionError("native encoded transport must not call publish()")

    async def publish_many(self, items: list[tuple[str, EventEnvelope]]) -> list[str]:
        raise AssertionError("native encoded transport must not call publish_many()")

    async def publish_encoded(self, stream: str, encoded: bytes) -> str:
        self.single_encoded.append((stream, encoded))
        return f"{len(self.single_encoded)}-0"

    async def publish_many_encoded(self, items: list[tuple[str, bytes]]) -> list[str]:
        self.batches_encoded.append(list(items))
        return [f"{i + 1}-0" for i in range(len(items))]


@pytest.mark.asyncio
async def test_streams_bus_serializes_payload_once_for_encoded_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import meteorjson

    from sandloom.core.config.settings import settings
    from sandloom.core.eventing import bus_base

    dumps_calls = 0
    real_dumps = meteorjson.dumps

    def counting_dumps(obj: Any, *args: Any, **kwargs: Any) -> bytes:
        nonlocal dumps_calls
        dumps_calls += 1
        return real_dumps(obj, *args, **kwargs)

    monkeypatch.setattr(bus_base.meteorjson, "dumps", counting_dumps)
    monkeypatch.setattr(settings, "event_payload_max_bytes", 1024)

    t = _EncodedTransport()
    bus = StreamsEventBus(InMemorySchemaRegistry(), t)  # type: ignore[arg-type]

    # Single publish_event with non-str key (OPT_NON_STR_KEYS) and big int fallback
    await bus.publish_event(
        CHANNEL,
        {1: "one", "n": 2},
        event_id="e1",
        prevalidated=True,
    )
    assert len(t.single_encoded) == 1
    ch, raw = t.single_encoded[0]
    assert ch == CHANNEL
    decoded = meteorjson.loads(raw)
    assert decoded["id"] == "e1"
    assert decoded["payload"] == {"1": "one", "n": 2}
    # 1 call for payload + 1 call for envelope wrapper (Fragment, no re-encode)
    assert dumps_calls == 2

    # Big int falls back to json.dumps while Fragment still wraps cleanly
    await bus.publish_event(
        CHANNEL,
        {"big": 2**80},
        event_id="e-big",
        prevalidated=True,
    )
    assert meteorjson.loads(t.single_encoded[1][1])["payload"] == {"big": 2**80}

    # Batch publish uses publish_many_encoded
    res = await bus.publish_event_batch(
        [
            OutboundEvent(CHANNEL, {"n": 10}, "v1", "b1"),
            OutboundEvent(CHANNEL, {2: "two"}, "v1", "b2"),
        ],
        prevalidated=True,
    )
    assert res.complete and res.published == 2
    assert len(t.batches_encoded) == 1
    assert [meteorjson.loads(raw)["id"] for _c, raw in t.batches_encoded[0]] == [
        "b1",
        "b2",
    ]
    assert meteorjson.loads(t.batches_encoded[0][1][1])["payload"] == {"2": "two"}

    # Oversized payload still rejected with ValueError
    monkeypatch.setattr(settings, "event_payload_max_bytes", 8)
    with pytest.raises(ValueError, match="Payload too large"):
        await bus.publish_event(
            CHANNEL,
            {"data": "too long"},
            event_id="too-big",
            prevalidated=True,
        )
    assert len(t.single_encoded) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [None, [], ["only-one"]])
async def test_streams_bus_refuses_publish_many_encoded_with_wrong_id_count(
    answer: Any,
) -> None:
    class _LyingEncoded(_EncodedTransport):
        async def publish_many_encoded(self, items: list[tuple[str, bytes]]) -> Any:
            return answer

    bus = StreamsEventBus(InMemorySchemaRegistry(), _LyingEncoded())  # type: ignore[arg-type]
    res = await bus.publish_event_batch(
        [OutboundEvent(CHANNEL, {"n": i}, "v1", str(i)) for i in range(2)],
        prevalidated=True,
    )
    assert res.published == 0 and not res.complete
    assert isinstance(res.error, PartialPublish)


@pytest.mark.asyncio
async def test_streams_bus_calls_plain_publish_when_subclass_overrides_only_plain() -> (
    None
):
    class _OverridePlain(_EncodedTransport):
        def __init__(self) -> None:
            super().__init__()
            self.plain: list[str] = []
            self.plain_batches: list[list[str]] = []

        async def publish(self, stream: str, envelope: EventEnvelope) -> str:
            self.plain.append(envelope["id"])
            return "1-0"

        async def publish_many(
            self, items: list[tuple[str, EventEnvelope]]
        ) -> list[str]:
            self.plain_batches.append([e["id"] for _s, e in items])
            return [f"{i + 1}-0" for i in range(len(items))]

    t = _OverridePlain()
    bus = StreamsEventBus(InMemorySchemaRegistry(), t)  # type: ignore[arg-type]
    await bus.publish_event(CHANNEL, {"n": 1}, event_id="p1", prevalidated=True)
    res = await bus.publish_event_batch(
        [OutboundEvent(CHANNEL, {"n": 2}, "v1", "p2")], prevalidated=True
    )
    assert res.complete
    assert t.plain == ["p1"]
    assert t.plain_batches == [["p2"]]
    assert t.single_encoded == []
    assert t.batches_encoded == []
