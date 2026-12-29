"""The first-segment route index dispatches exactly like Starlette's linear scan.

Every scenario runs against two copies of the same app — one with the index
installed, one without — and the responses must be identical: FULL-match
precedence in registration order (parameterised routes before literal ones
included), 405 from a PARTIAL match, ``redirect_slashes``, Mounts, websocket
routes, 404s, ``root_path`` and routes registered after installation.
"""

from __future__ import annotations

import importlib
import re
from collections.abc import Callable
from typing import Any, cast

import fastapi.routing as _fastapi_routing
import pytest
from fastapi import APIRouter, Depends, FastAPI, Request, WebSocket
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.routing import Match, Mount, Route, Router
from starlette.types import Receive, Scope, Send

from sandloom.core.http.route_index import (
    IndexedDispatch,
    RouteIndex,
    install_route_index,
)

_HAS_FASTAPI_ROUTER_APP = APIRouter.app is not Router.app
_HAS_INCLUDED_ROUTER = hasattr(_fastapi_routing, "_IncludedRouter")


def _build() -> FastAPI:
    app = FastAPI()

    @app.get("/")
    async def root() -> dict[str, str]:
        return {"route": "root"}

    # Parameterised FIRST segment registered before a literal route that it
    # also matches: the param route must keep winning (registration order).
    @app.get("/{section}/shadowed")
    async def param_first(section: str) -> dict[str, str]:
        return {"route": "param-first", "section": section}

    @app.get("/users/shadowed")
    async def users_shadowed() -> dict[str, str]:
        return {"route": "users-shadowed"}

    # The same precedence one trie level deeper (/api/v1/<param> first).
    @app.get("/api/v1/{resource}/x")
    async def deep_param(resource: str) -> dict[str, str]:
        return {"route": "deep-param", "resource": resource}

    @app.get("/api/v1/orgs/x")
    async def deep_literal() -> dict[str, str]:
        return {"route": "deep-literal"}

    @app.get("/api/v1/orgs/{org_id}/members")
    async def deep_members(org_id: int) -> dict[str, Any]:
        return {"route": "deep-members", "org": org_id}

    @app.get("/users/me")
    async def users_me() -> dict[str, str]:
        return {"route": "users-me"}

    @app.get("/users/{user_id}")
    async def user(user_id: int) -> dict[str, Any]:
        return {"route": "user", "id": user_id}

    # Same path, two methods registered separately: GET-only first, so a POST
    # PARTIAL-matches it before FULL-matching the second route.
    @app.get("/items")
    async def list_items() -> dict[str, str]:
        return {"route": "items-get"}

    @app.post("/items")
    async def create_item() -> dict[str, str]:
        return {"route": "items-post"}

    @app.put("/only-put")
    async def only_put() -> dict[str, str]:
        return {"route": "only-put"}

    @app.get("/trailing/")
    async def trailing() -> dict[str, str]:
        return {"route": "trailing"}

    @app.websocket("/ws/echo")
    async def ws_echo(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_text("echo:" + await websocket.receive_text())
        await websocket.close()

    sub = Router(routes=[Route("/file", endpoint=_plain("mounted-file"))])
    app.mount("/static", sub)
    return app


def _plain(label: str) -> Callable[..., Any]:
    from starlette.responses import JSONResponse

    async def endpoint(request: Any) -> Any:
        return JSONResponse({"route": label, "path": request.url.path})

    return endpoint


@pytest.fixture
def clients() -> tuple[TestClient, TestClient]:
    linear, indexed = _build(), _build()
    assert install_route_index(indexed.router) is True
    assert isinstance(indexed.router.middleware_stack, IndexedDispatch)
    return (
        TestClient(linear, follow_redirects=False),
        TestClient(indexed, follow_redirects=False),
    )


def _same(clients: tuple[TestClient, TestClient], method: str, path: str) -> Any:
    linear, indexed = clients
    a = linear.request(method, path)
    b = indexed.request(method, path)
    assert (a.status_code, a.content) == (b.status_code, b.content), path
    for header in ("allow", "location"):
        assert a.headers.get(header) == b.headers.get(header), (path, header)
    return b


@pytest.mark.parametrize(
    ("method", "path", "status", "route"),
    [
        ("GET", "/", 200, "root"),
        ("GET", "/users/me", 200, "users-me"),
        ("GET", "/users/42", 200, "user"),
        ("GET", "/users/shadowed", 200, "param-first"),  # order precedence
        ("GET", "/anything/shadowed", 200, "param-first"),
        ("GET", "/items", 200, "items-get"),
        ("POST", "/items", 200, "items-post"),  # PARTIAL then FULL
        ("GET", "/static/file", 200, "mounted-file"),
        ("GET", "/api/v1/orgs/x", 200, "deep-param"),  # order, one level down
        ("GET", "/api/v1/orgs/5/members", 200, "deep-members"),
    ],
)
def test_full_matches_are_identical(
    clients: tuple[TestClient, TestClient],
    method: str,
    path: str,
    status: int,
    route: str,
) -> None:
    response = _same(clients, method, path)
    assert response.status_code == status
    assert response.json()["route"] == route


def test_405_comes_from_the_first_partial_match(
    clients: tuple[TestClient, TestClient],
) -> None:
    response = _same(clients, "DELETE", "/items")
    assert response.status_code == 405
    # The FIRST partial (GET route): FastAPI >=0.163 advertises HEAD alongside GET.
    expected_allow = "GET, HEAD" if _HAS_FASTAPI_ROUTER_APP else "GET"
    assert response.headers["allow"] == expected_allow
    assert _same(clients, "GET", "/only-put").status_code == 405


def test_404_and_unknown_segments(clients: tuple[TestClient, TestClient]) -> None:
    assert _same(clients, "GET", "/nope").status_code == 404
    assert _same(clients, "GET", "/nope/deeper/still").status_code == 404
    assert _same(clients, "GET", "/users/not-an-int/x").status_code == 404
    assert _same(clients, "GET", "/static/missing").status_code == 404


def test_redirect_slashes(clients: tuple[TestClient, TestClient]) -> None:
    added = _same(clients, "GET", "/trailing")
    assert added.status_code == 307
    assert added.headers["location"].endswith("/trailing/")
    stripped = _same(clients, "GET", "/users/me/")
    assert stripped.status_code == 307
    assert stripped.headers["location"].endswith("/users/me")
    # A Mount reached without its trailing slash redirects too.
    assert _same(clients, "GET", "/static").status_code in (307, 404)


def test_redirect_slashes_disabled_is_honoured() -> None:
    linear, indexed = _build(), _build()
    for app in (linear, indexed):
        app.router.redirect_slashes = False
    install_route_index(indexed.router)
    pair = (
        TestClient(linear, follow_redirects=False),
        TestClient(indexed, follow_redirects=False),
    )
    assert _same(pair, "GET", "/trailing").status_code == 404


def test_websocket_routes(clients: tuple[TestClient, TestClient]) -> None:
    for client in clients:
        with client.websocket_connect("/ws/echo") as ws:
            ws.send_text("hi")
            assert ws.receive_text() == "echo:hi"
    from starlette.websockets import WebSocketDisconnect

    for client in clients:
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws/missing") as ws:
                ws.receive_text()


def test_routes_added_after_install_are_dispatched(
    clients: tuple[TestClient, TestClient],
) -> None:
    for client in clients:

        @client.app.get("/late/{n}")  # type: ignore[attr-defined, untyped-decorator]
        async def late(n: int) -> dict[str, Any]:
            return {"route": "late", "n": n}

    assert _same(clients, "GET", "/late/3").json() == {"route": "late", "n": 3}


@pytest.mark.parametrize("edit", ["swap", "restore_and_readd", "insert_remove"])
def test_in_place_route_edits_keeping_the_size_rebuild_the_index(edit: str) -> None:
    """Same-length in-place edits must not leave the index on stale routes."""
    linear, indexed = _build(), _build()
    install_route_index(indexed.router)
    pair = (
        TestClient(linear, follow_redirects=False),
        TestClient(indexed, follow_redirects=False),
    )
    _same(pair, "GET", "/users/me")  # build the index on the original routes
    for app in (linear, indexed):
        routes = app.router.routes
        if edit == "swap":
            position = next(
                i for i, r in enumerate(routes) if getattr(r, "path", "") == "/users/me"
            )
            routes[position] = Route("/users/me", endpoint=_plain("swapped"))
        elif edit == "restore_and_readd":
            saved = list(routes)

            @app.get("/extra/{n}")
            async def extra(n: int) -> dict[str, Any]:
                return {"route": "extra", "n": n}

            routes[:] = [*saved[:-1], routes[-1]]
        else:
            routes.insert(0, Route("/users/me", endpoint=_plain("inserted")))
            routes.pop()
    expected = {
        "swap": "swapped",
        "restore_and_readd": None,
        "insert_remove": "inserted",
    }
    response = _same(pair, "GET", "/users/me")
    if expected[edit] is not None:
        assert response.json()["route"] == expected[edit]
    if edit == "restore_and_readd":
        assert _same(pair, "GET", "/extra/2").json() == {"route": "extra", "n": 2}


def test_root_path_is_respected() -> None:
    linear, indexed = _build(), _build()
    install_route_index(indexed.router)
    pair = (
        TestClient(linear, root_path="/api", follow_redirects=False),
        TestClient(indexed, root_path="/api", follow_redirects=False),
    )
    assert _same(pair, "GET", "/api/users/me").json()["route"] == "users-me"
    assert _same(pair, "GET", "/users/me").json()["route"] == "users-me"


def test_custom_route_classes_and_mounts_are_in_every_bucket() -> None:
    class AnyPath(Route):
        def matches(self, scope: Scope) -> tuple[Match, Scope]:
            return Match.FULL, {}

    custom = AnyPath("/custom", endpoint=_plain("custom"))
    mount = Mount("/static", routes=[])
    literal = Route("/users/me", endpoint=_plain("me"))
    param = Route("/{x}/y", endpoint=_plain("param"))
    index = RouteIndex([literal, custom, mount, param])
    assert index.candidates("/users/me") == (literal, custom, mount, param)
    assert index.candidates("/other/y") == (custom, mount, param)
    assert index.candidates("") == (literal, custom, mount, param)


def test_install_is_idempotent_and_skips_routers_with_middleware() -> None:
    app = _build()
    assert install_route_index(app.router) is True
    stack = app.router.middleware_stack
    assert install_route_index(app.router) is True
    assert app.router.middleware_stack is stack

    from starlette.middleware import Middleware
    from starlette.middleware.gzip import GZipMiddleware

    wrapped = Router(routes=[], middleware=[Middleware(GZipMiddleware)])
    assert install_route_index(wrapped) is False


# --------------------------------------------------------------------------- #
# The real platform app: for every registered route and method, the index
# resolves the same route as the linear scan.
# --------------------------------------------------------------------------- #

_PARAM = re.compile(r"\{([^}:]+)(?::([^}]+))?\}")


def test_platform_console_routes_get_a_bucket_per_module() -> None:
    """Each module's console routes (/api/v1/platform/<module>/...) are keyed
    by their module, so the platform bucket does not grow with modules."""
    routes = [
        Route(f"/api/v1/platform/m{i}/items/{{x}}", endpoint=_plain(str(i)))
        for i in range(8)
    ]
    index = RouteIndex(routes)
    assert index.candidates("/api/v1/platform/m3/items/1") == (routes[3],)


def test_install_refuses_router_subclass_with_custom_app() -> None:
    class CustomRouter(APIRouter):
        async def app(self, scope: Scope, receive: Receive, send: Send) -> None:
            await super().app(scope, receive, send)

    custom = CustomRouter()
    assert install_route_index(custom) is False


def _build_with_included_routers() -> tuple[FastAPI, APIRouter, APIRouter]:
    app = FastAPI()

    @app.get("/top/{section}")
    async def top_param(section: str) -> dict[str, str]:
        return {"route": "top-param", "section": section}

    # Included literal route after a top-level param route: param wins.
    outer = APIRouter(prefix="/outer")
    inner = APIRouter(prefix="/inner")

    @inner.get("/items/me")
    async def inner_me(request: Request) -> dict[str, Any]:
        route = request.scope.get("route")
        return {
            "route": "inner-me",
            "route_path": getattr(route, "path", None),
        }

    @inner.get("/items/{item_id:int}")
    async def inner_item(item_id: int) -> dict[str, Any]:
        return {"route": "inner-item", "id": item_id}

    @inner.get("/trailing/")
    async def inner_trailing() -> dict[str, str]:
        return {"route": "inner-trailing"}

    @inner.post("/method")
    async def inner_method_post() -> dict[str, str]:
        return {"route": "inner-method-post"}

    @inner.get("/method")
    async def inner_method_get() -> dict[str, str]:
        return {"route": "inner-method-get"}

    @inner.websocket("/ws/echo")
    async def inner_ws(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_text("inc:" + await websocket.receive_text())
        await websocket.close()

    inner.routes.append(Route("/raw", endpoint=_plain("inner-raw")))
    inner.mount("/mounted", Router(routes=[Route("/f", endpoint=_plain("inc-mount"))]))

    outer.include_router(inner)

    @outer.delete("/only-delete")
    async def outer_only_delete() -> dict[str, str]:
        return {"route": "outer-only-delete"}

    app.include_router(outer, prefix="/api/v1")

    # Shared router included twice under different prefixes and dependencies.
    shared = APIRouter()

    def _tag_dep(request: Request) -> str:
        return str(request.url.path)

    @shared.get("/ping")
    async def shared_ping(dep_path: str = Depends(_tag_dep)) -> dict[str, str]:
        return {"route": "shared-ping", "dep_path": dep_path}

    app.include_router(shared, prefix="/shared-a")
    app.include_router(shared, prefix="/shared-b")

    # Router shadowed by top_param.
    shadowed = APIRouter(prefix="/top")

    @shadowed.get("/literal")
    async def shadowed_literal() -> dict[str, str]:
        return {"route": "shadowed-literal"}

    app.include_router(shadowed)

    # Custom APIRoute subclass inside an included router.
    class CustomAPIRoute(APIRoute):
        pass

    custom_sub = APIRouter(prefix="/custom", route_class=CustomAPIRoute)

    @custom_sub.get("/hello")
    async def custom_hello(request: Request) -> dict[str, Any]:
        route = request.scope.get("route")
        return {
            "route": "custom-hello",
            "is_custom": isinstance(route, CustomAPIRoute),
        }

    app.include_router(custom_sub)
    return app, outer, inner


def test_included_routers_dispatch_identically_to_linear_scan() -> None:
    linear, _, _ = _build_with_included_routers()
    indexed, _, _ = _build_with_included_routers()
    assert install_route_index(indexed.router) is True
    pair = (
        TestClient(linear, follow_redirects=False),
        TestClient(indexed, follow_redirects=False),
    )

    assert _same(pair, "GET", "/api/v1/outer/inner/items/me").json() == {
        "route": "inner-me",
        "route_path": "/api/v1/outer/inner/items/me"
        if not _HAS_INCLUDED_ROUTER
        else "/inner/items/me",
    }
    assert _same(pair, "GET", "/api/v1/outer/inner/items/7").json() == {
        "route": "inner-item",
        "id": 7,
    }
    if _HAS_INCLUDED_ROUTER:
        assert _same(pair, "GET", "/api/v1/outer/raw").json()["route"] == "inner-raw"
        assert (
            _same(pair, "GET", "/api/v1/outer/mounted/f").json()["route"] == "inc-mount"
        )
    else:
        assert _same(pair, "GET", "/api/v1/raw").json()["route"] == "inner-raw"
        assert _same(pair, "GET", "/api/v1/outer/mounted/f").status_code == 404
    assert _same(pair, "GET", "/top/literal").json()["route"] == "top-param"
    assert _same(pair, "GET", "/shared-a/ping").json() == {
        "route": "shared-ping",
        "dep_path": "/shared-a/ping",
    }
    assert _same(pair, "GET", "/shared-b/ping").json() == {
        "route": "shared-ping",
        "dep_path": "/shared-b/ping",
    }
    assert _same(pair, "GET", "/custom/hello").json() == {
        "route": "custom-hello",
        "is_custom": True,
    }

    # 404 / 405 / redirect_slashes / HEAD fallback.
    assert _same(pair, "GET", "/api/v1/outer/inner/missing").status_code == 404
    assert _same(pair, "GET", "/api/v1/outer/inner/items/not-int").status_code == 404
    assert _same(pair, "GET", "/api/v1/outer/only-delete").status_code == 405
    assert _same(pair, "DELETE", "/api/v1/outer/inner/method").status_code == 405
    assert _same(pair, "HEAD", "/api/v1/outer/inner/method").status_code in (200, 405)

    added = _same(pair, "GET", "/api/v1/outer/inner/trailing")
    assert added.status_code == 307
    assert added.headers["location"].endswith("/api/v1/outer/inner/trailing/")

    stripped = _same(pair, "GET", "/api/v1/outer/inner/items/me/")
    assert stripped.status_code == 307
    assert stripped.headers["location"].endswith("/api/v1/outer/inner/items/me")

    # WebSocket inside nested included router.
    for client in pair:
        with client.websocket_connect("/api/v1/outer/inner/ws/echo") as ws:
            ws.send_text("ok")
            assert ws.receive_text() == "inc:ok"


def test_included_routers_are_indexed_by_effective_prefix() -> None:
    app = FastAPI()
    for i in range(8):
        sub = APIRouter(prefix=f"/m{i}")

        @sub.get("/items/{item_id}")
        async def item(item_id: int, _i: int = i) -> dict[str, int]:
            return {"m": _i, "id": item_id}

        app.include_router(sub, prefix="/api/v1/platform")

    index = RouteIndex(app.router.routes)
    # Only the m3 route is in the /api/v1/platform/m3 bucket (no linear scan
    # across all 8 included routers).
    candidates = index.candidates("/api/v1/platform/m3/items/9")
    assert len(candidates) == 1
    assert getattr(candidates[0], "path", None) in (
        "/api/v1/platform/m3/items/{item_id}",
        "/m3/items/{item_id}",
    )


@pytest.mark.skipif(
    not _HAS_INCLUDED_ROUTER,
    reason="FastAPI 0.136 copies routes at include_router() time",
)
def test_routes_added_to_included_router_after_install_rebuild_index() -> None:
    linear, linear_outer, linear_inner = _build_with_included_routers()
    indexed, indexed_outer, indexed_inner = _build_with_included_routers()
    install_route_index(indexed.router)
    pair = (
        TestClient(linear, follow_redirects=False),
        TestClient(indexed, follow_redirects=False),
    )
    # Warm the index before mutating nested routers.
    assert _same(pair, "GET", "/api/v1/outer/inner/items/me").status_code == 200

    for inner in (linear_inner, indexed_inner):

        @inner.get("/late-inner/{n}")
        async def late_inner(n: int) -> dict[str, Any]:
            return {"route": "late-inner", "n": n}

    for outer in (linear_outer, indexed_outer):

        @outer.get("/late-outer")
        async def late_outer() -> dict[str, str]:
            return {"route": "late-outer"}

    assert _same(pair, "GET", "/api/v1/outer/inner/late-inner/4").json() == {
        "route": "late-inner",
        "n": 4,
    }
    assert _same(pair, "GET", "/api/v1/outer/late-outer").json() == {
        "route": "late-outer"
    }

    # Replacing an included router's .routes list object must invalidate the index.
    dispatch = indexed.router.middleware_stack
    assert isinstance(dispatch, IndexedDispatch)
    prev_index = dispatch.index
    for inner in (linear_inner, indexed_inner):
        inner.routes = list(inner.routes)
    assert prev_index.is_current(indexed.router.routes) is False
    assert dispatch.index is not prev_index
    assert _same(pair, "GET", "/api/v1/outer/inner/late-inner/4").json() == {
        "route": "late-inner",
        "n": 4,
    }

    # In-place mount append on an included router (does not bump _routes_version
    # in FastAPI 0.170.1): indexed dispatch must still match the linear scan.
    for inner in (linear_inner, indexed_inner):
        inner.mount(
            "/late-mount", Router(routes=[Route("/x", endpoint=_plain("late-mount"))])
        )
    _same(pair, "GET", "/api/v1/outer/late-mount/x")


def test_included_custom_router_subclass_is_dispatched_without_flattening() -> None:
    class CustomIncludedRouter(APIRouter):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.matched_calls = 0

        def matches(self, scope: Scope) -> tuple[Match, Scope]:
            self.matched_calls += 1
            result: tuple[Match, Scope] = cast(Any, super()).matches(scope)
            return result

    def _make() -> tuple[FastAPI, CustomIncludedRouter]:
        app = FastAPI()
        sub = CustomIncludedRouter(prefix="/cust")

        @sub.get("/ping")
        async def ping() -> dict[str, str]:
            return {"route": "cust-ping"}

        app.include_router(sub)
        return app, sub

    linear, _ = _make()
    indexed, idx_sub = _make()
    install_route_index(indexed.router)
    pair = (
        TestClient(linear, follow_redirects=False),
        TestClient(indexed, follow_redirects=False),
    )
    assert _same(pair, "GET", "/cust/ping").json() == {"route": "cust-ping"}
    if _HAS_INCLUDED_ROUTER:
        assert idx_sub.matched_calls >= 1


@pytest.mark.skipif(
    not _HAS_FASTAPI_ROUTER_APP,
    reason="FastAPI >=0.163 APIRouter.app required",
)
def test_fastapi_router_app_form_limits_and_max_body_size() -> None:
    import inspect

    sig = inspect.signature(APIRouter.include_router)
    if "max_body_size" not in sig.parameters or "form_limits" not in sig.parameters:
        pytest.skip("max_body_size/form_limits not supported by this FastAPI version")

    def _make() -> FastAPI:
        app = FastAPI()
        outer = APIRouter(prefix="/outer")
        inner = APIRouter(prefix="/inner")

        @inner.post("/echo")
        async def echo(request: Request) -> dict[str, Any]:
            body = await request.body()
            fastapi_scope = request.scope.get("fastapi", {})
            return {
                "len": len(body),
                "form_limits": fastapi_scope.get("form_limits"),
            }

        cast(Any, outer).include_router(
            inner, max_body_size=16, form_limits={"max_fields": 5}
        )
        cast(Any, app).include_router(outer, form_limits={"max_files": 7})
        return app

    linear, indexed = _make(), _make()
    install_route_index(indexed.router)
    pair = (
        TestClient(linear, follow_redirects=False),
        TestClient(indexed, follow_redirects=False),
    )
    a_ok = pair[0].post("/outer/inner/echo", content=b"12345678")
    b_ok = pair[1].post("/outer/inner/echo", content=b"12345678")
    assert (a_ok.status_code, a_ok.json()) == (b_ok.status_code, b_ok.json())
    assert b_ok.json()["form_limits"] == {"max_files": 7, "max_fields": 5}

    a_big = pair[0].post("/outer/inner/echo", content=b"x" * 64)
    b_big = pair[1].post("/outer/inner/echo", content=b"x" * 64)
    assert a_big.status_code == b_big.status_code == 413


@pytest.mark.skipif(
    not _HAS_FASTAPI_ROUTER_APP or not hasattr(_fastapi_routing, "_route_selected"),
    reason="FastAPI telemetry hook required",
)
def test_fastapi_telemetry_route_selected_is_identical() -> None:
    request_telemetry = importlib.import_module(
        "fastapi.telemetry._api"
    )._RequestTelemetry

    def _capture(app: FastAPI, method: str, path: str) -> tuple[int, str | None]:
        recorded: dict[str, Any] = {}

        class TelemetryMiddleware:
            def __init__(self, inner: Any) -> None:
                self.inner = inner

            async def __call__(
                self, scope: Scope, receive: Receive, send: Send
            ) -> None:
                if scope["type"] == "http":
                    tel = request_telemetry(span=None, span_method=scope["method"])
                    scope["fastapi.telemetry"] = tel
                    try:
                        await self.inner(scope, receive, send)
                    finally:
                        recorded["route"] = tel.route
                    return
                await self.inner(scope, receive, send)

        wrapped = TelemetryMiddleware(app)
        resp = TestClient(wrapped, follow_redirects=False).request(method, path)
        return resp.status_code, recorded.get("route")

    linear, _, _ = _build_with_included_routers()
    indexed, _, _ = _build_with_included_routers()
    install_route_index(indexed.router)

    for method, path in [
        ("GET", "/api/v1/outer/inner/items/me"),
        ("GET", "/api/v1/outer/inner/items/7"),
        ("GET", "/api/v1/outer/inner/trailing"),
        ("GET", "/api/v1/outer/inner/method"),
        ("DELETE", "/api/v1/outer/inner/method"),
        ("GET", "/api/v1/outer/inner/mounted/f"),
    ]:
        assert _capture(linear, method, path) == _capture(indexed, method, path), (
            method,
            path,
        )
