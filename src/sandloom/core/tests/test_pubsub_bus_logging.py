"""The broadcast bus logs a failure by its type, never the driver's error text.

A broadcast driver's error names the host and port (``redis://user:pw@host``)
and a payload can ride in it; ``logger.exception`` wrote all of that, with the
traceback, into the log. These tests put a secret-bearing error through each
log site and look for it in the records.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any

import pytest

from sandloom.core.eventing.envelope import EventEnvelope
from sandloom.core.eventing.pubsub_bus import BroadcastEventBus
from sandloom.core.schema.registry import InMemorySchemaRegistry

SECRET = "redis://user:hunter2@10.9.8.7:6379/0 payload=card-4242"
LOGGER = "sandloom.core.eventing.event_bus"


class _FailingBroadcast:
    async def publish(self, channel: str, payload: bytes) -> None:
        raise ConnectionError(SECRET)


def _envelope() -> EventEnvelope:
    return EventEnvelope(
        id="e1",
        channel="core.thing.v1",
        schema_version="v1",
        trace_id=None,
        emitted_at="2026-01-01T00:00:00+00:00",
        payload={"n": 1},
    )


def _assert_type_only(caplog: pytest.LogCaptureFixture, type_name: str) -> None:
    records = [r for r in caplog.records if r.name == LOGGER]
    assert records, "the failure was not logged"
    for record in records:
        assert record.levelno >= logging.WARNING
        _assert_no_value_or_traceback(record)
        assert type_name in record.getMessage()
        assert "hunter2" not in caplog.text
        assert "10.9.8.7" not in caplog.text
        assert "card-4242" not in caplog.text


def _assert_no_value_or_traceback(record: logging.LogRecord) -> None:
    """No ``exc_info``: the error value and the traceback hold the driver's
    error text."""
    assert record.exc_info is None, "no traceback: it carries the error text"


@pytest.mark.asyncio
async def test_a_failed_broadcast_publish_logs_the_type_and_still_raises(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bus = BroadcastEventBus(InMemorySchemaRegistry(), broadcast=_FailingBroadcast())
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        with pytest.raises(ConnectionError):  # the relay must see it and retry
            await bus._publish_to_transport("core.thing.v1", _envelope())
    _assert_type_only(caplog, "ConnectionError")


@pytest.mark.asyncio
async def test_a_failed_delivery_logs_the_type_only(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    bus = BroadcastEventBus(InMemorySchemaRegistry())

    async def boom(*_args: Any) -> None:
        raise ConnectionError(SECRET)

    monkeypatch.setattr(bus, "_pubsub_envelope", lambda *_a: _envelope())
    monkeypatch.setattr(bus, "_fan_out", boom)
    message = SimpleNamespace(channel="core.thing.v1", payload=b"{}")
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        await bus._deliver("core.thing.v1", message)
    _assert_type_only(caplog, "ConnectionError")


@pytest.mark.asyncio
async def test_a_failed_callback_logs_the_full_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A callback is application code: its traceback is what finds the bug (the
    # transport branches above keep the type only).
    bus = BroadcastEventBus(InMemorySchemaRegistry())

    async def callback(_envelope: EventEnvelope) -> None:
        raise ValueError("handler bug")

    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        await bus._invoke_callback(callback, "core.thing.v1", _envelope())
    records = [r for r in caplog.records if r.name == LOGGER]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    assert "ValueError" in records[0].getMessage()
    assert records[0].exc_info is not None
    _type, value, traceback = records[0].exc_info
    assert isinstance(value, ValueError)
    assert traceback is not None
    assert "handler bug" in caplog.text


class _FailingSubscribe:
    async def subscribe(self, channels: list[str]) -> Any:
        raise ConnectionError(SECRET)


@pytest.mark.asyncio
async def test_a_lost_subscription_logs_the_type_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bus = BroadcastEventBus(InMemorySchemaRegistry(), broadcast=_FailingSubscribe())
    logged = asyncio.Event()

    class _SignalHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if "lost the subscription" in record.getMessage():
                logged.set()

    handler = _SignalHandler()
    logger = logging.getLogger(LOGGER)
    logger.addHandler(handler)

    async def callback(_envelope: EventEnvelope) -> None:
        return None

    try:
        with caplog.at_level(logging.DEBUG, logger=LOGGER):
            await bus.subscribe("core.thing.v1", callback)
            await asyncio.wait_for(logged.wait(), timeout=5.0)
            await bus.close()
    finally:
        logger.removeHandler(handler)
    lost = [r for r in caplog.records if "lost the subscription" in r.getMessage()]
    assert lost, "the lost subscription was not logged"
    _assert_type_only(caplog, "ConnectionError")


@pytest.mark.asyncio
async def test_fan_out_bounds_spawned_tasks_to_semaphore() -> None:
    """Burst fan-out must block on _callback_semaphore before spawning tasks
    so _bg_tasks stays bounded and slots are released even on cancellation."""
    bus = BroadcastEventBus(InMemorySchemaRegistry())
    bus._callback_semaphore = asyncio.Semaphore(2)
    gate = asyncio.Event()
    started = asyncio.Event()
    running = 0

    async def slow_cb(_envelope: EventEnvelope) -> None:
        nonlocal running
        running += 1
        if running == 2:
            started.set()
        await gate.wait()

    bus._subs["core.burst.v1"] = [slow_cb, slow_cb, slow_cb, slow_cb, slow_cb]
    fan_task = asyncio.create_task(
        bus._fan_out("core.burst.v1", "core.burst.v1", _envelope())
    )
    await asyncio.wait_for(started.wait(), timeout=1)
    await asyncio.sleep(0.02)

    assert len(bus._bg_tasks) == 2
    assert not fan_task.done()

    gate.set()
    await asyncio.wait_for(fan_task, timeout=1)
    await bus.close()
    assert bus._callback_semaphore._value == 2
