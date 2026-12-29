"""Regression tests for route walkers unwrapping FastAPI >=0.163 _IncludedRouter."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import APIRouter, Depends
from fastapi.dependencies.utils import get_dependant
from fastapi.routing import APIRoute

from sandloom.core.cli import admin as cli_admin
from sandloom.core.cli.inspection import processes
from sandloom.core.guard_order import (
    authenticates,
    gate_order_problems,
    guard_order_problems,
    iter_api_routes,
    mark_idempotency_guard,
)
from sandloom.core.route_markers import stamp_routes
from sandloom.core.route_policy import public
from sandloom.core.route_snapshots import (
    kernel_routes,
    module_route_snapshots,
    route_entries,
)
from sandloom.core.testing import observed


class _FakeEffectiveContext:
    """Mimics ``fastapi.routing._EffectiveRouteContext`` (non-APIRoute dataclass)."""

    def __init__(
        self,
        original_route: Any,
        *,
        path: str = "",
        methods: set[str] | None = None,
        dependant: Any = None,
        endpoint: Any = None,
        name: str = "",
        starlette_route: Any = None,
    ) -> None:
        self.original_route = original_route
        self.starlette_route = starlette_route
        self.path = path
        self.methods = set() if methods is None else methods
        self.dependant = dependant
        self.endpoint = endpoint
        self.name = name


class _FakeIncludedRouter:
    """Mimics ``fastapi.routing._IncludedRouter``: no ``.routes`` or ``.dependant``."""

    def __init__(
        self,
        contexts: list[Any],
        *,
        low_priority: list[Any] | None = None,
    ) -> None:
        self._contexts = contexts
        self._low_priority = list(low_priority or ())

    def effective_route_contexts(self) -> Any:
        return iter(self._contexts)

    def effective_low_priority_routes(self) -> list[Any]:
        return list(self._low_priority)


def _api_context(
    router: APIRouter,
    *,
    full_path: str,
    extra_dependencies: tuple[Any, ...] = (),
) -> _FakeEffectiveContext:
    orig = next(r for r in router.routes if isinstance(r, APIRoute))
    dep = get_dependant(path=full_path, call=orig.endpoint)
    for param in [*extra_dependencies, *orig.dependencies]:
        dep.dependencies.append(
            get_dependant(path=full_path, call=param.dependency, name=None)
        )
    return _FakeEffectiveContext(
        orig,
        path=full_path,
        methods=set(orig.methods or ()),
        dependant=dep,
        endpoint=orig.endpoint,
        name=orig.name,
    )


def _make_endpoint() -> Any:
    async def _handler() -> dict[str, int]:
        return {"ok": 1}

    return _handler


def test_guard_order_unwraps_included_router() -> None:
    @authenticates
    async def _auth() -> str:
        return "u1"

    @mark_idempotency_guard
    async def _idem() -> str:
        return "k1"

    async def _bind_tenant() -> None:
        return None

    async def _org_gate() -> None:
        return None

    _bind_tenant.__sandloom_binds_tenant__ = True  # type: ignore[attr-defined]
    _org_gate.__sandloom_org_params__ = ("org_id",)  # type: ignore[attr-defined]

    r_idem = APIRouter()
    r_idem.post("/orders", dependencies=[Depends(_idem), Depends(_auth)])(
        _make_endpoint()
    )
    r_gate = APIRouter()
    r_gate.get("/items", dependencies=[Depends(_org_gate), Depends(_bind_tenant)])(
        _make_endpoint()
    )

    inner = _FakeIncludedRouter([_api_context(r_idem, full_path="/api/v1/orders")])
    outer = _FakeIncludedRouter(
        [inner],
        low_priority=[_api_context(r_gate, full_path="/api/v1/items")],
    )

    found = list(iter_api_routes([outer]))
    assert [r.path for r in found] == ["/api/v1/orders", "/api/v1/items"]

    guard_problems = guard_order_problems([outer])
    assert len(guard_problems) == 1
    assert "POST /api/v1/orders" in guard_problems[0]

    gate_problems = gate_order_problems([outer])
    assert len(gate_problems) == 1
    assert "GET /api/v1/items" in gate_problems[0]


def test_route_snapshots_unwrap_included_router() -> None:
    r_mod = APIRouter()
    r_mod.get("/widgets", dependencies=[public(reason="probe")])(_make_endpoint())
    r_kernel = APIRouter()
    r_kernel.get("/health", dependencies=[public(reason="probe")])(_make_endpoint())

    mod_ctx = _api_context(r_mod, full_path="/api/v1/widgets")
    kernel_ctx = _api_context(r_kernel, full_path="/internal/health")
    mod_inc = _FakeIncludedRouter([mod_ctx])
    kernel_inc = _FakeIncludedRouter([kernel_ctx])
    stamp_routes([mod_inc], "demo.widgets")

    app = SimpleNamespace(routes=[mod_inc, kernel_inc])

    assert [e["path"] for e in route_entries(app.routes)] == [
        "/api/v1/widgets",
        "/internal/health",
    ]

    snaps = module_route_snapshots(app)
    assert list(snaps) == ["demo.widgets"]
    assert [(r["method"], r["path"]) for r in snaps["demo.widgets"]["routes"]] == [
        ("GET", "/api/v1/widgets")
    ]

    kernel = kernel_routes(app)
    assert [(r["method"], r["path"]) for r in kernel] == [("GET", "/internal/health")]


def test_route_snapshots_mount_no_duplicate_or_leak() -> None:
    from fastapi import FastAPI
    from starlette.routing import Mount

    sub_app = FastAPI()
    sub_mod = APIRouter()
    sub_mod.get("/mod-in-mount", dependencies=[public(reason="probe")])(
        _make_endpoint()
    )
    sub_kernel = APIRouter()
    sub_kernel.get("/kern-in-mount", dependencies=[public(reason="probe")])(
        _make_endpoint()
    )
    sub_app.include_router(sub_mod)
    stamp_routes(sub_app.routes[-1:], "demo.mounted")
    sub_app.include_router(sub_kernel)

    # Unstamped Mount holding both a module-stamped and an unstamped APIRoute.
    app = SimpleNamespace(routes=[Mount("/sub", app=sub_app)])

    snaps = module_route_snapshots(app)
    assert list(snaps) == ["demo.mounted"]
    assert [(r["method"], r["path"]) for r in snaps["demo.mounted"]["routes"]] == [
        ("GET", "/mod-in-mount")
    ]

    kernel = kernel_routes(app)
    assert [(r["method"], r["path"]) for r in kernel] == [("GET", "/kern-in-mount")]

    # Module-stamped Mount holding an unstamped APIRoute must not claim it.
    stamped_mount = Mount("/other", app=sub_app)
    stamp_routes([stamped_mount], "demo.owner")
    app2 = SimpleNamespace(routes=[stamped_mount])
    snaps2 = module_route_snapshots(app2)
    assert snaps2["demo.owner"]["routes"] == []
    assert [(r["method"], r["path"]) for r in snaps2["demo.mounted"]["routes"]] == [
        ("GET", "/mod-in-mount")
    ]
    assert [(r["method"], r["path"]) for r in kernel_routes(app2)] == [
        ("GET", "/kern-in-mount")
    ]


def test_cli_admin_page_path_unwraps_included_router() -> None:
    r_console = APIRouter()
    r_console.get("/admin")(_make_endpoint())
    r_console.get("/set-password", name=cli_admin.LINK_PAGE_ROUTE)(_make_endpoint())

    console_inc = _FakeIncludedRouter(
        [
            _api_context(
                APIRouter(routes=[r_console.routes[0]]),
                full_path="/admin",
            ),
            _api_context(
                APIRouter(routes=[r_console.routes[1]]),
                full_path="/admin/set-password",
            ),
        ]
    )
    stamp_routes([console_inc], "demo.console")
    core = SimpleNamespace(app=SimpleNamespace(routes=[console_inc]))
    assert cli_admin._page_path(core) == "/admin/set-password"

    r_dup = APIRouter()
    r_dup.get("/other", name=cli_admin.LINK_PAGE_ROUTE)(_make_endpoint())
    dup_inc = _FakeIncludedRouter(
        [_api_context(r_dup, full_path="/other/set-password")]
    )
    stamp_routes([dup_inc], "demo.other")
    dup_core = SimpleNamespace(app=SimpleNamespace(routes=[console_inc, dup_inc]))
    with pytest.raises(SystemExit, match="2 routes are named"):
        cli_admin._page_path(dup_core)


def test_inspection_route_sources_unwraps_included_router() -> None:
    r_mod = APIRouter()
    r_mod.get("/entries")(_make_endpoint())
    mod_ctx = _api_context(r_mod, full_path="/api/v1/entries")
    ws_like = SimpleNamespace(endpoint=_make_endpoint(), methods=None, path="/ws")
    inc = _FakeIncludedRouter([mod_ctx, ws_like])
    stamp_routes([inc], "demo.journal")

    root = Path(__file__).resolve().parent
    sources = processes.route_sources(SimpleNamespace(routes=[inc]), root)
    assert ("demo.journal", "GET", "/api/v1/entries") in sources
    assert sources[("demo.journal", "GET", "/api/v1/entries")] is not None


def test_observed_unwraps_included_router(monkeypatch: pytest.MonkeyPatch) -> None:
    r_mod = APIRouter()
    r_mod.post("/charge")(_make_endpoint())
    inc = _FakeIncludedRouter([_api_context(r_mod, full_path="/api/v1/charge")])
    stamp_routes([inc], "demo.billing")

    modules: dict[tuple[str, str], str] = {}
    apps: set[int] = set()
    monkeypatch.setattr(observed, "_modules", modules)
    monkeypatch.setattr(observed, "_apps", apps)
    monkeypatch.setattr(observed._risk, "set_effect_observer", lambda _fn: None)

    app = SimpleNamespace(routes=[inc])
    observed.observe(app)
    assert modules == {("POST", "/api/v1/charge"): "demo.billing"}
