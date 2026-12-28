from __future__ import annotations

import logging
import types

import pytest

from sandloom.core.config.settings import settings as global_settings
from sandloom.core.eventing import memory_bus
from sandloom.core.eventing.memory_bus import InMemoryEventBus
from sandloom.core.observability.logging import init_logging
from sandloom.core.testing import register_event_schemas


@pytest.mark.asyncio
async def test_event_payload_size_guard(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    bus: InMemoryEventBus,
) -> None:
    # enforce tiny size
    monkeypatch.setattr(global_settings, "event_payload_max_bytes", 50)
    # small ok
    register_event_schemas(["core.system.heartbeat.v1"], target=bus)
    await bus.publish_event("core.system.heartbeat.v1", {"x": "ok"})
    # large fails
    big_payload = {"data": "x" * 100}
    with pytest.raises(ValueError, match="Payload too large"):
        await bus.publish_event("core.system.heartbeat.v1", big_payload)


@pytest.mark.asyncio
async def test_event_callback_time_budget(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    bus: InMemoryEventBus,
) -> None:
    monkeypatch.setattr(global_settings, "event_callback_time_budget_seconds", 0.05)
    now = [100.0]
    monkeypatch.setattr(
        memory_bus, "time", types.SimpleNamespace(perf_counter=lambda: now[0])
    )

    slow_called = False

    async def slow_cb(msg: dict[str, object]) -> None:
        nonlocal slow_called
        slow_called = True
        now[0] += 0.08

    register_event_schemas(["core.system.heartbeat.v1"], target=bus)
    await bus.subscribe("core.system.heartbeat.v1", slow_cb)
    with caplog.at_level(logging.WARNING):
        await bus.publish_event("core.system.heartbeat.v1", {"x": 1})
        await bus.drain()
    assert slow_called
    # check warning message present
    assert any(
        "Callback slow channel=core.system.heartbeat.v1" in r.getMessage()
        for r in caplog.records
    )


@pytest.mark.asyncio
async def test_safe_task_wrapper(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from sandloom.core.observability import guardrails as guardrails_mod
    from sandloom.core.observability.guardrails import safe_task

    async def boom() -> int:
        raise RuntimeError("fail")

    captured: list[str] = []

    def policy(exc: BaseException) -> None:
        captured.append(str(exc))

    result = await safe_task(boom, on_error=policy)
    assert result is None
    assert captured and "fail" in captured[0]

    now = [10.0]
    monkeypatch.setattr(
        guardrails_mod, "time", types.SimpleNamespace(perf_counter=lambda: now[0])
    )

    async def slow() -> int:
        now[0] += 0.02
        return 5

    with caplog.at_level(
        logging.WARNING, logger="sandloom.core.observability.guardrails"
    ):
        out = await safe_task(slow, time_budget=0.001)
    assert out == 5
    assert any(
        "Safe task exceeded time budget 0.001s (0.020s)" in r.getMessage()
        for r in caplog.records
    )


def test_redaction_formatter_masks_sensitive(caplog: pytest.LogCaptureFixture) -> None:
    init_logging()
    logger = logging.getLogger("sandloom.core.testredact")
    with caplog.at_level(logging.INFO):
        logger.info({"password": "abc123", "note": "ok"})
    text = caplog.text
    assert "***" in text
    assert "abc123" not in text


def test_guardrails_module_has_a_docstring() -> None:
    # GLM review #12: the docstring sat after the imports (a no-op string
    # expression), so the module had no __doc__.
    from sandloom.core.observability import guardrails

    assert guardrails.__doc__ and "guardrail" in guardrails.__doc__.lower()
