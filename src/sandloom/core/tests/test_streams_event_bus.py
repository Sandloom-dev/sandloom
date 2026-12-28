"""StreamsEventBus: durable at-least-once delivery over an EventTransport.

Uses MemoryTransport + a patched in-memory cache (for the dedupe inbox) so the
test is hermetic and deterministic. Proves: a subscriber receives published
events, an event published before the subscriber existed is still delivered
(durability), a handler that raises leaves the message for redelivery, and the
same event id is not delivered twice.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from sandloom.core.eventing import consumer_inbox
from sandloom.core.eventing.consumer_inbox import ConsumerInbox
from sandloom.core.eventing.envelope import EventEnvelope
from sandloom.core.eventing.memory_transport import MemoryTransport
from sandloom.core.eventing.streams_bus import StreamsEventBus
from sandloom.core.eventing.subscriptions import SubscriptionHandle, SubscriptionState
from sandloom.core.testing import InMemoryCache
from sandloom.core.tests._schemas import PermissiveSchemaRegistry


@pytest.fixture(autouse=True)
def _fake_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """The dedupe inbox reads its cache through ``infra.access.cache``: an
    in-memory one, so no driver package (Redis included) is involved."""
    store = InMemoryCache()
    monkeypatch.setattr(consumer_inbox, "cache", lambda name="default": store)


def _bus(transport: MemoryTransport) -> StreamsEventBus:
    return StreamsEventBus(PermissiveSchemaRegistry(), transport, poll_interval=0.01)


@pytest.mark.asyncio
async def test_cancel_mid_batch_acks_prior_successes() -> None:
    transport = MemoryTransport()
    bus = _bus(transport)
    channel, group = "core.test.v1", "g.cancel"
    blocked = asyncio.Event()

    async def handler(envelope: EventEnvelope) -> None:
        if envelope["id"] == "second":
            blocked.set()
            await asyncio.Event().wait()

    bus._subs[(channel, group)] = [handler]
    await transport.ensure_group(channel, group)
    for event_id in ("first", "second"):
        await transport.publish(
            channel,
            EventEnvelope(
                id=event_id,
                channel=channel,
                schema_version="v1",
                trace_id=None,
                emitted_at="2026-01-01T00:00:00+00:00",
                payload={},
            ),
        )
    batch = await transport.consume(channel, group=group, consumer="c1")
    dispatch = asyncio.create_task(
        bus._dispatch_batch(channel, group, batch, ConsumerInbox("cancel-test"))
    )
    await asyncio.wait_for(blocked.wait(), timeout=1)
    dispatch.cancel()
    with pytest.raises(asyncio.CancelledError):
        await dispatch
    pending = await transport.consume(channel, group=group, consumer="c1")
    assert [item.envelope["id"] for item in pending] == ["second"]


@pytest.mark.asyncio
async def test_handler_timeout_leaves_delivery_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sandloom.core.config.settings import settings

    monkeypatch.setattr(settings, "event_handler_timeout_seconds", 0.01)
    started = asyncio.Event()

    async def handler(_envelope: EventEnvelope) -> None:
        started.set()
        await asyncio.Event().wait()

    result = await StreamsEventBus._run_callbacks_outcome(
        "core.test.v1",
        [handler],
        EventEnvelope(
            id="timeout",
            channel="core.test.v1",
            schema_version="v1",
            trace_id=None,
            emitted_at="2026-01-01T00:00:00+00:00",
            payload={},
        ),
    )
    assert started.is_set()
    assert result == "failed"


@pytest.mark.asyncio
async def test_stalled_handle_degrades_without_failing_idle_consumer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sandloom.core.eventing import subscriptions

    clock = [100.0]
    monkeypatch.setattr(subscriptions.time, "monotonic", lambda: clock[0])

    async def close() -> None:
        return None

    handle = SubscriptionHandle(close)
    handle.mark_running()
    clock[0] += 1000
    assert handle.state is SubscriptionState.RUNNING
    handle.mark_processing(30)
    clock[0] += 31
    assert handle.state is SubscriptionState.RETRYING
    assert "deadline" in (handle.snapshot().last_error or "")
    handle.mark_progress()
    assert handle.state is SubscriptionState.RUNNING


def test_reconnect_backoff_is_capped_and_jittered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sandloom.core.eventing import streams_bus

    monkeypatch.setattr(
        streams_bus.settings, "event_streams_reconnect_base_seconds", 1.0
    )
    monkeypatch.setattr(
        streams_bus.settings, "event_streams_reconnect_max_seconds", 8.0
    )
    monkeypatch.setattr(streams_bus.random, "uniform", lambda a, b: (a + b) / 2)
    assert [StreamsEventBus._reconnect_delay(n) for n in range(1, 7)] == [
        0.75,
        1.5,
        3.0,
        6.0,
        6.0,
        6.0,
    ]


@pytest.mark.asyncio
async def test_subscription_reports_transport_loss_and_recovery() -> None:
    failed = asyncio.Event()

    class _FlakyTransport(MemoryTransport):
        async def consume(self, *args, **kwargs):
            if not failed.is_set():
                failed.set()
                raise ConnectionError("redis unavailable")
            return await super().consume(*args, **kwargs)

    bus = _bus(_FlakyTransport())

    async def handler(_env) -> None:
        return None

    handle = await bus.subscribe("core.test.v1", handler, group="g.health")
    await asyncio.wait_for(failed.wait(), timeout=1)

    assert handle.state is SubscriptionState.RETRYING
    await handle.wait_ready(timeout=1)
    assert handle.state is SubscriptionState.RUNNING
    await bus.close()


@pytest.mark.asyncio
async def test_unsubscribe_stops_only_its_handle_within_shared_group() -> None:
    bus = _bus(MemoryTransport())

    async def first(_env) -> None:
        return None

    async def second(_env) -> None:
        return None

    first_handle = await bus.subscribe("core.test.v1", first, group="g.shared")
    second_handle = await bus.subscribe("core.test.v1", second, group="g.shared")

    bus.unsubscribe("core.test.v1", first)
    await asyncio.sleep(0)

    assert first_handle.state is SubscriptionState.STOPPED
    assert second_handle.state is SubscriptionState.RUNNING
    await bus.close()


@pytest.mark.asyncio
async def test_subscriber_receives_published_event() -> None:
    bus = _bus(MemoryTransport())
    got: list[str] = []
    fired = asyncio.Event()

    async def handler(env) -> None:
        got.append(env["id"])
        fired.set()

    await bus.subscribe("core.test.v1", handler)
    await bus.publish_event("core.test.v1", {"n": 1})
    await asyncio.wait_for(fired.wait(), timeout=2.0)
    assert len(got) == 1
    await bus.close()


@pytest.mark.asyncio
async def test_event_published_before_subscribe_is_delivered() -> None:
    transport = MemoryTransport()
    # Ensure the group exists, publish "while offline", then subscribe.
    await transport.ensure_group("core.test.v1", "g.test")
    bus = _bus(transport)
    got: list[str] = []
    fired = asyncio.Event()

    async def handler(env) -> None:
        got.append(env["id"])
        fired.set()

    await bus.publish_event("core.test.v1", {"n": 1})
    await bus.subscribe("core.test.v1", handler, group="g.test")
    await asyncio.wait_for(fired.wait(), timeout=2.0)
    assert len(got) == 1
    await bus.close()


@pytest.mark.asyncio
async def test_failed_handler_leaves_message_for_redelivery() -> None:
    transport = MemoryTransport()
    bus = _bus(transport)
    attempts: list[str] = []
    succeeded = asyncio.Event()
    fail_first = {"do": True}

    async def handler(env) -> None:
        attempts.append(env["id"])
        if fail_first["do"]:
            fail_first["do"] = False
            raise RuntimeError("transient")
        succeeded.set()

    await bus.subscribe("core.test.v1", handler, group="g.r")
    await bus.publish_event("core.test.v1", {"n": 1})
    # First attempt raises (unacked -> redelivered), second succeeds.
    await asyncio.wait_for(succeeded.wait(), timeout=2.0)
    assert len(attempts) >= 2
    await bus.close()


@pytest.mark.asyncio
async def test_wildcard_subscription_rejected() -> None:
    bus = _bus(MemoryTransport())
    with pytest.raises(ValueError, match="wildcard"):
        await bus.subscribe("core.*", lambda _env: None)  # type: ignore[arg-type,return-value]
    await bus.close()


@pytest.mark.asyncio
async def test_durable_consumer_dedupes_redelivery_without_cache_inbox(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A group of durable callbacks never touches the cache inbox: a
    redelivered event id is dropped by the DB claim (here an in-memory one)."""
    from contextlib import asynccontextmanager

    from sandloom.core.consumers.callbacks import build_consumer_callback
    from sandloom.core.eventing import consumer_inbox as transport_mod
    from sandloom.core.sql_alchemy import durable_inbox

    claimed: set[tuple[str, str]] = set()

    class _Claims:
        def __init__(self, consumer: str) -> None:
            self._consumer = consumer

        async def claim(self, _session: Any, event_id: str) -> bool:
            key = (self._consumer, event_id)
            if key in claimed:
                return False
            claimed.add(key)
            return True

    cache_calls: list[Any] = []

    def _no_cache(*args: Any, **_k: Any) -> Any:
        cache_calls.append(args)  # the inbox fails open: record, then raise
        raise RuntimeError("durable consumers must not use the cache inbox")

    monkeypatch.setattr(durable_inbox, "DurableConsumerInbox", _Claims)
    monkeypatch.setattr(transport_mod, "cache", _no_cache)

    @asynccontextmanager
    async def opener(_database: str) -> Any:
        yield object()

    applied: list[str] = []

    async def handler(_session: Any, envelope: EventEnvelope) -> None:
        applied.append(envelope["id"])

    callback = build_consumer_callback(
        name="c.durable",
        database="default",
        handler=handler,
        durable=True,
        opener=opener,
        metric_processed="p",
        metric_failed="f",
        labels={"consumer": "c.durable"},
    )
    transport = MemoryTransport()
    bus = _bus(transport)
    channel, group = "core.test.v1", "g.durable"
    bus._subs[(channel, group)] = [callback]
    await transport.ensure_group(channel, group)
    envelope = EventEnvelope(
        id="same",
        channel=channel,
        schema_version="v1",
        trace_id=None,
        emitted_at="2026-01-01T00:00:00+00:00",
        payload={},
    )
    for _ in range(2):  # the relay redelivered the same event id
        await transport.publish(channel, envelope)
    inbox = ConsumerInbox("durable-test")
    for _ in range(2):
        batch = await transport.consume(channel, group=group, consumer="c1")
        await bus._dispatch_batch(channel, group, batch, inbox)

    assert applied == ["same"]
    assert transport.pending_count(channel, group) == 0
    assert cache_calls == []


class _LeasedTransport(MemoryTransport):
    """MemoryTransport with the Redis transport's lease surface."""

    #: Lease renewal is declared, as the Redis transport declares it.
    supported_features = MemoryTransport.supported_features | {"lease_renewal"}

    def renew_interval_seconds(self) -> float:
        return 0.01

    def __init__(self) -> None:
        super().__init__()
        self.renewals: list[list[str]] = []
        self.lose_lease = False
        self.on_renew: Any = None

    async def renew_pending(self, deliveries: Any, consumer: str) -> None:
        self.renewals.append([d.id for d in deliveries])
        if self.on_renew is not None:
            self.on_renew(len(self.renewals))
        if self.lose_lease:
            raise RuntimeError("Streams delivery lease lost; aborting active handler")


async def _leased_batch(
    transport: _LeasedTransport, handler: Any, *, n: int = 1
) -> tuple[StreamsEventBus, list[Any]]:
    bus = _bus(transport)
    channel, group = "core.test.v1", "g.lease"
    bus._subs[(channel, group)] = [handler]
    await transport.ensure_group(channel, group)
    for i in range(n):
        await transport.publish(
            channel,
            EventEnvelope(
                id=f"e{i}",
                channel=channel,
                schema_version="v1",
                trace_id=None,
                emitted_at="2026-01-01T00:00:00+00:00",
                payload={},
            ),
        )
    return bus, await transport.consume(channel, group=group, consumer="c1")


async def _dispatch_leased(bus: StreamsEventBus, batch: list[Any]) -> None:
    lease = bus._batch_lease("core.test.v1", "g.lease", "c1")
    await bus._dispatch_with_lease(
        "core.test.v1", "g.lease", batch, ConsumerInbox("lease-test"), "c1", lease
    )


@pytest.mark.asyncio
async def test_fast_batch_runs_inline_without_a_renewal() -> None:
    transport = _LeasedTransport()
    bus, batch = await _leased_batch(transport, _noop_handler, n=3)
    tasks_before = len(asyncio.all_tasks())

    await _dispatch_leased(bus, batch)

    assert transport.renewals == []
    assert len(asyncio.all_tasks()) == tasks_before
    assert transport.pending_count("core.test.v1", "g.lease") == 0


async def _noop_handler(_envelope: EventEnvelope) -> None:
    return None


@pytest.mark.asyncio
async def test_long_handler_is_renewed_until_the_batch_ends() -> None:
    transport = _LeasedTransport()
    seen: list[str] = []
    two_renewals = asyncio.Event()
    transport.on_renew = lambda count: two_renewals.set() if count >= 2 else None

    async def handler(envelope: EventEnvelope) -> None:
        seen.append(envelope["id"])
        if envelope["id"] == "e1":
            await asyncio.wait_for(two_renewals.wait(), timeout=5)

    bus, batch = await _leased_batch(transport, handler, n=2)
    lease = bus._batch_lease("core.test.v1", "g.lease", "c1")
    assert lease is not None
    tasks_before = len(asyncio.all_tasks())
    await bus._dispatch_with_lease(
        "core.test.v1", "g.lease", batch, ConsumerInbox("lease-test"), "c1", lease
    )

    assert seen == ["e0", "e1"]
    assert len(transport.renewals) >= 2
    # Every renewal covers exactly the batch's still-unacked entries.
    assert all(batch[1].id in ids for ids in transport.renewals)
    assert all(set(ids) <= {d.id for d in batch} for ids in transport.renewals)
    # No timer or renewal task outlives the batch.
    assert lease.active is False
    assert lease._timer is None
    assert lease._renewal is None
    assert len(asyncio.all_tasks()) == tasks_before


@pytest.mark.asyncio
@pytest.mark.parametrize("swallow", [False, True])
async def test_lost_lease_cancels_the_active_handler_and_raises(swallow: bool) -> None:
    transport = _LeasedTransport()
    transport.lose_lease = True
    cancelled = asyncio.Event()

    async def handler(_envelope: EventEnvelope) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            if not swallow:
                raise

    bus, batch = await _leased_batch(transport, handler)
    with pytest.raises(RuntimeError, match="lease lost"):
        await asyncio.wait_for(_dispatch_leased(bus, batch), timeout=5)

    assert cancelled.is_set()
    task = asyncio.current_task()
    assert task is not None and task.cancelling() == 0  # the loop keeps running
    if not swallow:  # neither acked nor marked: redelivered to a successor
        assert transport.pending_count("core.test.v1", "g.lease") == 1


@pytest.mark.asyncio
async def test_stop_during_lost_lease_still_cancels_the_consume_loop() -> None:
    transport = _LeasedTransport()
    started = asyncio.Event()
    lease_cancelled = asyncio.Event()
    loop_task: asyncio.Task[None] | None = None

    async def handler(_envelope: EventEnvelope) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # Shutdown races the lease loss: cancel the owner while the lease
            # cancellation is already unwinding the handler.
            lease_cancelled.set()
            assert loop_task is not None
            loop_task.cancel()
            raise

    bus, batch = await _leased_batch(transport, handler)
    loop_task = asyncio.create_task(_dispatch_leased(bus, batch))
    await asyncio.wait_for(started.wait(), timeout=5)
    transport.lose_lease = True
    await asyncio.wait_for(lease_cancelled.wait(), timeout=5)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(loop_task, timeout=5)


@pytest.mark.asyncio
async def test_lost_lease_skips_flush_of_prior_successes_and_preserves_error() -> None:
    """When lease renewal fails mid-batch, finally must not ack or mark_processed
    deliveries from that batch (including prior successes) and must raise lease.error."""
    transport = _LeasedTransport()
    marked: list[str] = []
    acked: list[str] = []
    second_started = asyncio.Event()

    async def handler(envelope: EventEnvelope) -> None:
        if envelope["id"] == "e1":
            second_started.set()
            transport.lose_lease = True
            await asyncio.Event().wait()

    class _RecordingInbox:
        async def processed_many(self, ids: list[str]) -> set[str]:
            return set()

        async def mark_processed_many(self, ids: list[str]) -> None:
            marked.extend(ids)

    orig_ack_many = transport.ack_many

    async def recording_ack(deliveries: list[Any]) -> None:
        acked.extend(d.envelope["id"] for d in deliveries)
        await orig_ack_many(deliveries)

    transport.ack_many = recording_ack  # type: ignore[method-assign]
    bus, batch = await _leased_batch(transport, handler, n=2)
    lease = bus._batch_lease("core.test.v1", "g.lease", "c1")
    with pytest.raises(RuntimeError, match="lease lost"):
        await asyncio.wait_for(
            bus._dispatch_with_lease(
                "core.test.v1", "g.lease", batch, _RecordingInbox(), "c1", lease
            ),
            timeout=2,
        )

    assert second_started.is_set()
    assert marked == []
    assert acked == []
    assert transport.pending_count("core.test.v1", "g.lease") == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("poison_first", [True, False])
async def test_poison_error_does_not_mask_sibling_transient_error(
    poison_first: bool,
) -> None:
    """A transient failure in any sibling callback keeps the outcome 'failed'
    so the delivery is retried instead of being dead-lettered prematurely."""
    from sandloom.core.eventing.delivery import PoisonEventError

    async def poison_cb(_envelope: EventEnvelope) -> None:
        raise PoisonEventError("bad schema for me")

    async def transient_cb(_envelope: EventEnvelope) -> None:
        raise RuntimeError("temporary db blip")

    callbacks = [poison_cb, transient_cb] if poison_first else [transient_cb, poison_cb]
    outcome = await StreamsEventBus._run_callbacks_outcome(
        "core.test.v1",
        callbacks,
        EventEnvelope(
            id="mix",
            channel="core.test.v1",
            schema_version="v1",
            trace_id=None,
            emitted_at="2026-01-01T00:00:00+00:00",
            payload={},
        ),
    )
    assert outcome == "failed"


@pytest.mark.asyncio
async def test_unsubscribe_and_handle_close_clear_inventory_and_stats() -> None:
    transport = MemoryTransport()
    bus = _bus(transport)
    channel = "core.cleanup.v1"

    async def cb1(_envelope: EventEnvelope) -> None:
        return None

    async def cb2(_envelope: EventEnvelope) -> None:
        return None

    await bus.subscribe(channel, cb1, group="g1")
    key1 = (channel, "g1")
    bus._group_stats[key1] = {"lag": 0, "pending": 0, "observed_at": 0.0}
    bus.unsubscribe(channel, cb1)
    assert key1 not in bus._inventory_info
    assert key1 not in bus._group_stats

    handle = await bus.subscribe(channel, cb2, group="g2")
    key2 = (channel, "g2")
    bus._group_stats[key2] = {"lag": 0, "pending": 0, "observed_at": 0.0}
    await handle.close()
    assert key2 not in bus._inventory_info
    assert key2 not in bus._group_stats
    await bus.close()
