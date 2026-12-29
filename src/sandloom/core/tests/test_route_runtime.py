"""Unit tests for :func:`sandloom.core.http.route_runtime._runtime_app`.

Covers the inlined ``fastapi.routing.request_response`` behavior without
requiring Postgres or Redis:

* normal request dispatch and FastAPI exit-stack / ``response_awaited`` parity;
* request scope, write admission, lazy-UoW finish, durable-capture and cleanup
  ordering across success, exception, and ``function_stack`` unwind;
* FastAPI 0.170.1 ``HEAD`` fallback on ``StreamingResponse`` (guarded cleanly
  when ``_is_head_fallback`` / ``_HeadStream`` are absent on FastAPI 0.136.3).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from types import SimpleNamespace
from typing import Any

import fastapi.routing as fastapi_routing
import pytest
from fastapi import Request, Response
from fastapi.exceptions import FastAPIError
from starlette.responses import JSONResponse, StreamingResponse
from starlette.types import Message, Scope

from sandloom.core.http import route_runtime
from sandloom.core.idempotency import durable as _durable
from sandloom.core.route_policy import RoutePolicy
from sandloom.core.unit_of_work import request as _request

pytestmark = pytest.mark.asyncio

_FASTAPI_SCOPE_KEY = "fastapi"
_FASTAPI_HEAD_FALLBACK_KEY = "head_fallback"


def _policy(method: str = "GET", path: str = "/items") -> RoutePolicy:
    return RoutePolicy(method=method, path=path, auth="public", effect="read")


def _http_scope(
    method: str = "GET",
    path: str = "/items",
    *,
    head_fallback: bool = False,
) -> Scope:
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": [],
        "server": ("testserver", 80),
        "client": ("127.0.0.1", 1234),
        "state": {},
    }
    if head_fallback:
        scope[_FASTAPI_SCOPE_KEY] = {_FASTAPI_HEAD_FALLBACK_KEY: True}
    return scope


async def _call_asgi(
    app: Any,
    scope: Scope,
) -> tuple[int, dict[bytes, bytes], bytes, list[Message]]:
    messages: list[Message] = []
    sent_request = False
    disconnect = asyncio.Event()

    async def receive() -> Message:
        nonlocal sent_request
        if not sent_request:
            sent_request = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await disconnect.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        messages.append(message)

    await app(scope, receive, send)
    start = next(m for m in messages if m["type"] == "http.response.start")
    headers = dict(start.get("headers", []))
    body = b"".join(
        m.get("body", b"") for m in messages if m["type"] == "http.response.body"
    )
    return int(start["status"]), headers, body, messages


class _FakeLazyUnit:
    def __init__(self, events: list[str]) -> None:
        self._events = events
        self.session = None

    async def finish(self, exc: BaseException | None) -> None:
        self._events.append(f"lazy.finish:{type(exc).__name__ if exc else 'None'}")


class _HeadStreamStub(AsyncIterator[bytes]):
    """Mirror of FastAPI 0.170.1's ``fastapi.routing._HeadStream``."""

    def __init__(self, body: Any) -> None:
        self._sent = False
        if hasattr(body, "aclose"):
            self.aclose = body.aclose
        if hasattr(body, "close"):
            self.close = body.close

    async def __anext__(self) -> bytes:
        if self._sent:
            raise StopAsyncIteration
        self._sent = True
        return b""


def _is_head_fallback_stub(scope: Scope) -> bool:
    return scope.get(_FASTAPI_SCOPE_KEY, {}).get(_FASTAPI_HEAD_FALLBACK_KEY) is True


async def test_normal_request_exposes_exit_stacks_and_sends_response() -> None:
    seen: dict[str, bool] = {}

    async def handler(request: Request) -> Response:
        seen["inner"] = isinstance(
            request.scope.get("fastapi_inner_astack"), AsyncExitStack
        )
        seen["function"] = isinstance(
            request.scope.get("fastapi_function_astack"), AsyncExitStack
        )
        return JSONResponse({"ok": True}, headers={"x-test": "1"})

    app = route_runtime._runtime_app(
        handler, {"GET": _policy()}, SimpleNamespace(), capturing=False
    )
    status, headers, body, _ = await _call_asgi(app, _http_scope())

    assert status == 200
    assert headers[b"x-test"] == b"1"
    assert json.loads(body) == {"ok": True}
    assert seen == {"inner": True, "function": True}


async def test_response_not_awaited_raises_fastapi_error() -> None:
    class _SwallowExit:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *_: Any) -> bool:
            return True

    async def handler(request: Request) -> Response:
        stack: AsyncExitStack = request.scope["fastapi_inner_astack"]
        await stack.enter_async_context(_SwallowExit())
        raise RuntimeError("boom")

    app = route_runtime._runtime_app(
        handler, {"GET": _policy()}, SimpleNamespace(), capturing=False
    )
    with pytest.raises(FastAPIError, match="Response not awaited"):
        await _call_asgi(app, _http_scope())


async def test_runtime_brackets_order_on_success_and_durable_capture() -> None:
    events: list[str] = []
    bound: dict[str, Any] = {}
    pending = SimpleNamespace(response=None)

    class _SendingResponse(Response):
        async def __call__(self, scope: Scope, receive: Any, send: Any) -> None:
            events.append("response.send")
            bound["scope_during_send"] = _request._request_scope.get()
            bound["admission_during_send"] = _request._admission.get()
            await super().__call__(scope, receive, send)

    async def handler(request: Request) -> Response:
        scope = _request._request_scope.get()
        admission = _request._admission.get()
        assert scope is not None
        assert scope is admission
        bound["scope"] = scope
        scope.lazy = _FakeLazyUnit(events)

        async def on_function_unwind() -> None:
            events.append("function_stack.unwind")
            assert _request._request_scope.get() is scope
            assert _request._admission.get() is scope

        request.scope["fastapi_function_astack"].push_async_callback(on_function_unwind)
        events.append("handler")
        return _SendingResponse(content=b"ok", status_code=200)

    asgi = _http_scope()
    asgi["state"][_durable._DURABLE_ATTR] = pending
    app = route_runtime._runtime_app(
        handler, {"GET": _policy()}, SimpleNamespace(), capturing=True
    )
    status, _, body, _ = await _call_asgi(app, asgi)

    assert status == 200
    assert body == b"ok"
    assert isinstance(pending.response, Response)
    assert events == [
        "handler",
        "lazy.finish:None",
        "function_stack.unwind",
        "response.send",
    ]
    assert bound["scope_during_send"] is None
    assert bound["admission_during_send"] is None
    assert bound["scope"].request is None
    assert bound["scope"].lazy is None
    assert _request._request_scope.get() is None
    assert _request._admission.get() is None


async def test_runtime_rolls_back_lazy_unit_and_resets_vars_on_exception() -> None:
    events: list[str] = []
    captured: list[Any] = []

    async def handler(request: Request) -> Response:
        scope = _request._request_scope.get()
        assert scope is not None
        scope.lazy = _FakeLazyUnit(events)
        captured.append(scope)
        events.append("handler.raise")
        raise ValueError("fail")

    app = route_runtime._runtime_app(
        handler, {"GET": _policy()}, SimpleNamespace(), capturing=False
    )
    with pytest.raises(ValueError, match="fail"):
        await _call_asgi(app, _http_scope())

    assert events == ["handler.raise", "lazy.finish:ValueError"]
    assert captured[0].request is None
    assert captured[0].lazy is None
    assert _request._request_scope.get() is None
    assert _request._admission.get() is None


async def test_head_fallback_wraps_streaming_response_without_reading_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        fastapi_routing, "_is_head_fallback", _is_head_fallback_stub, raising=False
    )
    monkeypatch.setattr(fastapi_routing, "_HeadStream", _HeadStreamStub, raising=False)

    events: list[str] = []
    body_pulled = False
    original_response: StreamingResponse | None = None
    original_iterator: Any = None

    class _TrackedStream:
        def __init__(self) -> None:
            self._done = False

        def __aiter__(self) -> _TrackedStream:
            return self

        async def __anext__(self) -> bytes:
            nonlocal body_pulled
            body_pulled = True
            raise AssertionError("HEAD fallback must not read the stream body")

        async def aclose(self) -> None:
            events.append("stream.aclose")

    async def handler(request: Request) -> Response:
        nonlocal original_response, original_iterator
        scope = _request._request_scope.get()
        assert scope is not None
        scope.lazy = _FakeLazyUnit(events)
        original_iterator = _TrackedStream()
        original_response = StreamingResponse(
            original_iterator,
            status_code=200,
            headers={"x-stream": "yes"},
            media_type="text/plain",
        )
        events.append("handler")
        return original_response

    app = route_runtime._runtime_app(
        handler, {"GET": _policy()}, SimpleNamespace(), capturing=False
    )
    status, headers, body, _ = await _call_asgi(
        app, _http_scope(method="HEAD", head_fallback=True)
    )

    assert status == 200
    assert headers[b"x-stream"] == b"yes"
    assert body == b""
    assert body_pulled is False
    # Shallow copy: the original StreamingResponse keeps its own body_iterator.
    assert original_response is not None
    assert original_response.body_iterator is original_iterator
    assert events == ["handler", "lazy.finish:None"]
    assert _request._request_scope.get() is None
    assert _request._admission.get() is None


async def test_head_fallback_preserves_aclose_on_wrapped_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[Any] = []

    class _RecordingHeadStream(_HeadStreamStub):
        def __init__(self, body: Any) -> None:
            super().__init__(body)
            created.append(self)

    monkeypatch.setattr(
        fastapi_routing, "_is_head_fallback", _is_head_fallback_stub, raising=False
    )
    monkeypatch.setattr(
        fastapi_routing, "_HeadStream", _RecordingHeadStream, raising=False
    )

    closed = False

    class _ClosableStream:
        def __aiter__(self) -> _ClosableStream:
            return self

        async def __anext__(self) -> bytes:
            raise AssertionError("HEAD fallback must not read the stream body")

        async def aclose(self) -> None:
            nonlocal closed
            closed = True

    async def handler(request: Request) -> Response:
        return StreamingResponse(_ClosableStream())

    app = route_runtime._runtime_app(
        handler, {"GET": _policy()}, SimpleNamespace(), capturing=False
    )
    status, _, body, _ = await _call_asgi(
        app, _http_scope(method="HEAD", head_fallback=True)
    )

    assert status == 200
    assert body == b""
    assert len(created) == 1
    await created[0].aclose()
    assert closed is True


async def test_head_fallback_leaves_get_streams_and_non_streaming_responses_untouched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    head_stream_calls = 0

    class _CountingHeadStream(_HeadStreamStub):
        def __init__(self, body: Any) -> None:
            nonlocal head_stream_calls
            head_stream_calls += 1
            super().__init__(body)

    monkeypatch.setattr(
        fastapi_routing, "_is_head_fallback", _is_head_fallback_stub, raising=False
    )
    monkeypatch.setattr(
        fastapi_routing, "_HeadStream", _CountingHeadStream, raising=False
    )

    async def gen() -> AsyncIterator[bytes]:
        yield b"chunk-1:"
        yield b"chunk-2"

    async def stream_handler(request: Request) -> Response:
        return StreamingResponse(gen(), media_type="text/plain")

    async def json_handler(request: Request) -> Response:
        return JSONResponse({"plain": True})

    stream_app = route_runtime._runtime_app(
        stream_handler, {"GET": _policy()}, SimpleNamespace(), capturing=False
    )
    status, _, body, _ = await _call_asgi(
        stream_app, _http_scope(method="GET", head_fallback=False)
    )
    assert status == 200
    assert body == b"chunk-1:chunk-2"
    assert head_stream_calls == 0

    json_app = route_runtime._runtime_app(
        json_handler, {"GET": _policy()}, SimpleNamespace(), capturing=False
    )
    status, _, body, _ = await _call_asgi(
        json_app, _http_scope(method="HEAD", head_fallback=True)
    )
    assert status == 200
    assert json.loads(body) == {"plain": True}
    assert head_stream_calls == 0


async def test_missing_or_partial_head_fallback_helpers_stay_compatible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delattr(fastapi_routing, "_is_head_fallback", raising=False)
    monkeypatch.delattr(fastapi_routing, "_HeadStream", raising=False)

    async def gen() -> AsyncIterator[bytes]:
        yield b"hello"

    async def handler(request: Request) -> Response:
        return StreamingResponse(gen(), media_type="text/plain")

    app_absent = route_runtime._runtime_app(
        handler, {"GET": _policy()}, SimpleNamespace(), capturing=False
    )
    status, _, body, _ = await _call_asgi(
        app_absent, _http_scope(method="HEAD", head_fallback=True)
    )
    assert status == 200
    assert body == b"hello"

    monkeypatch.setattr(
        fastapi_routing, "_is_head_fallback", _is_head_fallback_stub, raising=False
    )
    app_partial = route_runtime._runtime_app(
        handler, {"GET": _policy()}, SimpleNamespace(), capturing=False
    )
    status, _, body, _ = await _call_asgi(
        app_partial, _http_scope(method="HEAD", head_fallback=True)
    )
    assert status == 200
    assert body == b"hello"
