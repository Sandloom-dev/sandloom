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
from contextvars import ContextVar
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import fastapi.routing as fastapi_routing
import pytest
from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import FastAPIError
from fastapi.routing import APIRoute
from starlette.responses import JSONResponse, StreamingResponse
from starlette.types import Message, Scope

from sandloom.core.facade._tenant_witness import (
    bound_tenant_policies,
    bound_tenant_routes,
)
from sandloom.core.http import route_runtime
from sandloom.core.idempotency import automatic as _automatic
from sandloom.core.idempotency import durable as _durable
from sandloom.core.loader.manifest import _routes as _manifest_routes
from sandloom.core.route_policy import RoutePolicy, public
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


# --------------------------------------------------------------------------- #
# FastAPI >=0.163 _EffectiveRouteContext & slotted Dependant compatibility
# --------------------------------------------------------------------------- #


class _FakeEffectiveContext:
    """Minimal stand-in for FastAPI >=0.163 ``_EffectiveRouteContext``:
    no ``get_route_handler`` method, writable ``app`` and ``__dict__``."""

    def __init__(
        self,
        original_route: APIRoute,
        *,
        path: str,
        max_body_size: int | None = None,
    ) -> None:
        self.original_route = original_route
        self.dependant = original_route.dependant
        self.methods = original_route.methods
        self.path = path
        self.name = original_route.name
        self.app: Any = None
        self.max_body_size = max_body_size

    def __getattr__(self, name: str) -> Any:
        if name == "get_route_handler":
            raise AttributeError(name)
        return getattr(self.original_route, name)


class _FakeIncludedRouter:
    """Minimal stand-in for FastAPI >=0.163 ``_IncludedRouter``."""

    def __init__(self, contexts: list[_FakeEffectiveContext]) -> None:
        self.dependant = None
        self._contexts = contexts

    def effective_route_contexts(self) -> list[_FakeEffectiveContext]:
        return self._contexts


async def test_runtime_handled_tolerates_missing_state_in_scope() -> None:
    async def handler(request: Request) -> Response:
        return JSONResponse({"ok": True})

    asgi = _http_scope()
    asgi.pop("state")
    app = route_runtime._runtime_app(
        handler, {"GET": _policy()}, SimpleNamespace(), capturing=True
    )
    status, _, body, _ = await _call_asgi(app, asgi)

    assert status == 200
    assert json.loads(body) == {"ok": True}


async def test_build_route_handler_and_wrap_body_limit_for_effective_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx_var: ContextVar[Any | None] = ContextVar("fake_eff_ctx", default=None)
    seen_ctx: list[Any] = []
    limit_calls: list[int] = []

    def fake_wrap(app: Any, max_body_size: int | None) -> Any:
        if max_body_size is None:
            return app
        limit_calls.append(max_body_size)

        async def limited(scope: Scope, receive: Any, send: Any) -> None:
            await app(scope, receive, send)

        return limited

    monkeypatch.setattr(
        fastapi_routing, "_effective_route_context_var", ctx_var, raising=False
    )
    monkeypatch.setattr(
        fastapi_routing, "wrap_app_with_body_limit", fake_wrap, raising=False
    )

    router = APIRouter()

    @router.get("/items", dependencies=[public(reason="test")])
    async def items() -> dict[str, bool]:
        return {"ok": True}

    original = router.routes[0]
    assert isinstance(original, APIRoute)
    ctx = _FakeEffectiveContext(original, path="/v1/items", max_body_size=64)

    def spy_get_handler() -> Any:
        seen_ctx.append(ctx_var.get())

        async def _handler(request: Request) -> Response:
            return JSONResponse({"ok": True})

        return _handler

    monkeypatch.setattr(original, "get_route_handler", spy_get_handler)

    handler = _durable._build_route_handler(ctx)
    assert callable(handler)
    assert seen_ctx == [ctx]
    assert ctx_var.get() is None

    wrapped = _durable._wrap_body_limit(ctx, handler)
    assert wrapped is not handler
    assert limit_calls == [64]

    ctx_unlimited = _FakeEffectiveContext(original, path="/v1/items")
    assert _durable._wrap_body_limit(ctx_unlimited, handler) is handler


async def test_install_route_runtime_and_durable_capture_wrap_effective_contexts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx_var: ContextVar[Any | None] = ContextVar("fake_eff_ctx", default=None)
    monkeypatch.setattr(
        fastapi_routing, "_effective_route_context_var", ctx_var, raising=False
    )

    router = APIRouter()

    @router.get("/pub", dependencies=[public(reason="test")])
    async def pub() -> dict[str, bool]:
        return {"pub": True}

    async def durable_dep() -> str:
        return "key"

    setattr(durable_dep, _durable._MODE_ATTR, _durable.GuardMode("durable", True))

    @router.post("/dur", dependencies=[public(reason="test"), Depends(durable_dep)])
    async def dur() -> dict[str, bool]:
        return {"dur": True}

    @router.post("/cap-only", dependencies=[Depends(durable_dep)])
    async def cap_only() -> dict[str, bool]:
        return {"cap": True}

    pub_route, dur_route, cap_route = router.routes
    assert isinstance(pub_route, APIRoute)
    assert isinstance(dur_route, APIRoute)
    assert isinstance(cap_route, APIRoute)

    pub_ctx = _FakeEffectiveContext(pub_route, path="/v1/pub")
    dur_ctx = _FakeEffectiveContext(dur_route, path="/v1/dur")
    cap_ctx = _FakeEffectiveContext(cap_route, path="/v1/cap-only")
    included = _FakeIncludedRouter([pub_ctx, dur_ctx])
    cap_included = _FakeIncludedRouter([cap_ctx])

    # install_route_runtime wraps both contexts once and marks durable capture.
    assert route_runtime.install_route_runtime([included], SimpleNamespace()) == 2
    assert route_runtime.install_route_runtime([included], SimpleNamespace()) == 0
    assert pub_ctx.app is not None
    assert dur_ctx.app is not None
    assert pub_ctx.__dict__.get(route_runtime._RUNTIME_ATTR) is True
    assert dur_ctx.__dict__.get(route_runtime._RUNTIME_ATTR) is True
    assert dur_ctx.__dict__.get(_durable._CAPTURING_ATTR) is True
    assert _durable.install_durable_capture([included]) == 0

    # install_durable_capture standalone wraps effective contexts idempotently.
    assert _durable.install_durable_capture([cap_included]) == 1
    assert _durable.install_durable_capture([cap_included]) == 0
    assert cap_ctx.app is not None
    assert cap_ctx.__dict__.get(_durable._CAPTURING_ATTR) is True


async def test_install_automatic_guard_handles_slotted_and_dict_dependants() -> None:
    @dataclass(slots=True)
    class _SlottedDependant:
        call: Any

    async def slotted_ep() -> dict[str, bool]:
        return {"slotted": True}

    slotted_route = SimpleNamespace(dependant=_SlottedDependant(call=slotted_ep))
    assert not hasattr(slotted_route.dependant, "__dict__")
    assert _automatic.install_automatic_guard(slotted_route, {"POST": "S"}) is True
    assert slotted_route.__dict__[_automatic.AUTO_ATTR] == {"POST": "S"}
    assert slotted_route.dependant.call is not slotted_ep
    assert _automatic.install_automatic_guard(slotted_route, {"POST": "S"}) is False

    class _DictDependant:
        def __init__(self, call: Any) -> None:
            self.call = call
            self.__dict__["is_coroutine_callable"] = False

    async def dict_ep() -> dict[str, bool]:
        return {"dict": True}

    dict_route = SimpleNamespace(dependant=_DictDependant(call=dict_ep))
    assert _automatic.install_automatic_guard(dict_route, {"POST": "S"}) is True
    assert "is_coroutine_callable" not in dict_route.dependant.__dict__


async def test_durable_guard_checks_effective_context_before_original_route(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def _fake_session_dep() -> AsyncIterator[Any]:
        yield SimpleNamespace(info={})

    monkeypatch.setattr(_durable, "_REQUEST_SESSION", (_fake_session_dep, "function"))

    async def _noop_claim(*args: Any, **kwargs: Any) -> Any:
        return SimpleNamespace()

    monkeypatch.setattr(_durable, "claim_durable", _noop_claim)

    router = APIRouter()

    async def dummy_dep() -> str:
        return "k"

    setattr(dummy_dep, _durable._MODE_ATTR, _durable.GuardMode("durable", True))

    @router.post("/pay", dependencies=[Depends(dummy_dep)])
    async def pay() -> dict[str, bool]:
        return {"paid": True}

    original = router.routes[0]
    assert isinstance(original, APIRoute)
    wrapped_ctx = _FakeEffectiveContext(original, path="/v1/pay")
    wrapped_ctx.__dict__[_durable._CAPTURING_ATTR] = True
    unwrapped_ctx = _FakeEffectiveContext(original, path="/v2/pay")

    dep = _durable._durable_guard(scope="pay", ttl_seconds=60, required=True)
    fake_app = SimpleNamespace(
        state=SimpleNamespace(
            core=SimpleNamespace(
                database=lambda _name="default": SimpleNamespace(
                    request_log=lambda: object()
                )
            )
        )
    )

    def _make_request(ctx: Any) -> Request:
        scope: Scope = _http_scope(method="POST", path=ctx.path)
        scope["app"] = fake_app
        scope["route"] = original
        scope["headers"] = [(b"idempotency-key", b"k-1")]
        scope["fastapi"] = {"effective_route_context": ctx}
        return Request(scope)

    # Already-wrapped context suppresses warning and leaves original untouched.
    with caplog.at_level("WARNING", logger="sandloom.core.idempotency"):
        key = await dep(_make_request(wrapped_ctx), db=SimpleNamespace(info={}))
    assert key == "k-1"
    assert caplog.records == []
    assert not original.__dict__.get(_durable._CAPTURING_ATTR)

    # Unwrapped context warns once and wraps the context (not original_route).
    with caplog.at_level("WARNING", logger="sandloom.core.idempotency"):
        await dep(_make_request(unwrapped_ctx), db=SimpleNamespace(info={}))
    assert len(caplog.records) == 1
    assert unwrapped_ctx.__dict__.get(_durable._CAPTURING_ATTR) is True
    assert not original.__dict__.get(_durable._CAPTURING_ATTR)


async def test_bound_tenant_and_manifest_unwrap_included_routers() -> None:
    class _FakeBoundPolicy:
        account = SimpleNamespace(kind="bound_tenant")

        def describe(self) -> str:
            return "BoundTenant()"

    async def policy_dep() -> None:
        return None

    policy_dep.__sandloom_policy__ = _FakeBoundPolicy()  # type: ignore[attr-defined]

    router = APIRouter()

    @router.post("/org-op", dependencies=[Depends(policy_dep)])
    async def org_op() -> dict[str, bool]:
        return {"ok": True}

    original = router.routes[0]
    assert isinstance(original, APIRoute)
    ctx = _FakeEffectiveContext(original, path="/v1/org-op")
    included = _FakeIncludedRouter([ctx])

    fake_app = SimpleNamespace(routes=[included])
    assert bound_tenant_routes(fake_app) == [(ctx, "BoundTenant()")]
    assert bound_tenant_policies(fake_app) == [("POST /v1/org-op", "BoundTenant()")]

    fake_draft = SimpleNamespace(
        routers=[(SimpleNamespace(routes=[included]), {"prefix": "/api"})]
    )
    entries = _manifest_routes("demo", fake_draft)
    assert [(e.module, e.method, e.path) for e in entries] == [
        ("demo", "POST", "/api/v1/org-op")
    ]
