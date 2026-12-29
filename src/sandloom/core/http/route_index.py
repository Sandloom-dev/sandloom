"""Route dispatch index: skip routes whose literal path prefix cannot match.

Starlette's :class:`~starlette.routing.Router` tries every route in
registration order and calls its ``matches`` (a regex match) until one fully
matches. With ~80 routes that linear scan costs tens of microseconds of CPU
per request, almost all of it spent on routes whose literal leading segments
(``/auth/...``, ``/api/v1/orgs/...``) can never match the request.

:class:`RouteIndex` keys every route by its leading LITERAL path segments (up
to :data:`MAX_DEPTH`; it stops at the first segment holding a ``{param}``)
and arranges the keys in a small trie. A request walks the trie along its own
leading segments as deep as it can and scans only that node's candidates:
every route whose key is a prefix of the walked path, in the ORIGINAL
registration order. Routes the index cannot reason about — a parameterised
first segment (``/{tenant}/...``), ``Mount`` / ``Host`` or any route class
with its own ``matches`` — have the empty key and so are candidates for every
request.

A route left out of a request's candidates requires a literal segment the
request does not have, so its regex can neither fully nor partially match:
dispatch is observably identical to the linear scan — same first FULL match
(registration-order precedence), same PARTIAL match ordering (405 and
FastAPI's ``HEAD``->``GET`` fallback), same ``redirect_slashes`` probe, same
404 fallback, same websocket handling, and (on FastAPI >=0.163) the same
``_IncludedRouter`` flattening, router form limits, body size limits,
low-priority routes, and telemetry hooks.

The index is rebuilt lazily whenever the router's route list (or, on FastAPI
>=0.163, any included ``APIRouter``'s route list) no longer holds exactly the
routes it was built from (replaced, resized, or edited in place), so routes
added or swapped after :func:`install_route_index` — e.g. by a composition
root or a test — are picked up (and a late route with a durable
``idempotency_guard`` gets its response-capture wrapper,
:func:`sandloom.core.idempotency.durable.install_durable_capture`, before it
serves).
"""

from __future__ import annotations

import logging
import operator
from collections.abc import Callable, Sequence
from typing import Any

import fastapi.routing as _fastapi_routing
from fastapi.routing import APIRoute, APIRouter, APIWebSocketRoute
from starlette.datastructures import URL
from starlette.responses import RedirectResponse
from starlette.routing import BaseRoute, Match, Mount, Route, Router, WebSocketRoute
from starlette.types import Receive, Scope, Send

from sandloom.core.idempotency.durable import install_durable_capture

logger = logging.getLogger("sandloom.core.http.route_index")

#: How many leading literal segments a route is keyed by. Four, so the
#: kernel-mounted console routes of each module (``/api/v1/platform/<module>``,
#: about 11 per module) get a bucket per module: at three they all shared
#: ``/api/v1/platform`` and that bucket grew with every module loaded.
MAX_DEPTH = 4

#: ``matches`` implementations known to be "regex over the route path" (plus
#: FastAPI's wrappers that only annotate the child scope). A route whose class
#: overrides ``matches`` any other way is never excluded from a scan.
_REGEX_MATCHERS = frozenset(
    {
        Route.matches,
        WebSocketRoute.matches,
        APIRoute.matches,
        APIWebSocketRoute.matches,
    }
)

#: Unwrapped router ``app`` methods supported by :class:`IndexedDispatch`.
#: FastAPI >=0.163 overrides :meth:`Router.app` on :class:`APIRouter`; earlier
#: versions inherit :meth:`Router.app`.
_DEFAULT_ROUTER_APPS: frozenset[Any] = frozenset({Router.app, APIRouter.app})
_FASTAPI_HAS_OWN_APP = APIRouter.app is not Router.app

# FastAPI >=0.163 routing internals (all absent on FastAPI 0.136.x).
_IncludedRouterType: type[Any] | None = getattr(
    _fastapi_routing, "_IncludedRouter", None
)
_APIRouteCandidateType: type[Any] | None = getattr(
    _fastapi_routing, "_APIRouteCandidate", None
)
_apply_router_form_limits: Callable[[Scope, Any], None] | None = getattr(
    _fastapi_routing, "_apply_router_form_limits", None
)
_route_selected: Callable[..., None] | None = getattr(
    _fastapi_routing, "_route_selected", None
)
_match_api_route: Callable[..., tuple[Match, Scope]] | None = getattr(
    _fastapi_routing, "_match_api_route", None
)
_update_scope: Callable[[Scope, Scope], None] | None = getattr(
    _fastapi_routing, "_update_scope", None
)
_get_fastapi_scope: Callable[[Scope], dict[str, Any]] | None = getattr(
    _fastapi_routing, "_get_fastapi_scope", None
)
_restore_fastapi_scope_key: Callable[[Scope, str, Any], None] | None = getattr(
    _fastapi_routing, "_restore_fastapi_scope_key", None
)
_pop_included_match: Callable[[Scope], Any] | None = getattr(
    _fastapi_routing, "_pop_included_match", None
)
_prefer_partial_match: Callable[[Scope, Scope, Scope], bool] | None = getattr(
    _fastapi_routing, "_prefer_partial_match", None
)
_wrap_app_with_body_limit: Callable[[Any, int | None], Any] | None = getattr(
    _fastapi_routing, "wrap_app_with_body_limit", None
)
_FASTAPI_EFFECTIVE_ROUTE_CONTEXT_KEY: str = getattr(
    _fastapi_routing,
    "_FASTAPI_EFFECTIVE_ROUTE_CONTEXT_KEY",
    "effective_route_context",
)
_FASTAPI_INCLUDED_ROUTER_KEY: str = getattr(
    _fastapi_routing, "_FASTAPI_INCLUDED_ROUTER_KEY", "included_router"
)
_FASTAPI_SCOPE_MISSING: Any = getattr(_fastapi_routing, "_SCOPE_MISSING", object())

_Key = tuple[str, ...]
_Snapshot = tuple[Any, Sequence[BaseRoute], int, tuple[BaseRoute, ...]]


def _path_key(path: Any) -> _Key:
    """The leading literal segments of ``path`` (``()`` when unindexable)."""
    if not isinstance(path, str) or not path.startswith("/"):
        return ()
    key: list[str] = []
    for segment in path[1:].split("/")[:MAX_DEPTH]:
        if "{" in segment:
            break  # parameterised from here on
        key.append(segment)
    return tuple(key)


def _route_key(route: BaseRoute) -> _Key:
    """The leading literal segments a route requires (``()``: any path)."""
    if getattr(type(route), "matches", None) not in _REGEX_MATCHERS:
        return ()  # Mount / Host / custom routes: candidates for every path
    return _path_key(getattr(route, "path", None))


def _is_plain_included_router(route: BaseRoute) -> bool:
    """True for FastAPI >=0.163 ``_IncludedRouter`` wrapping a plain ``APIRouter``."""
    return (
        _IncludedRouterType is not None
        and isinstance(route, _IncludedRouterType)
        and type(route.original_router) is APIRouter
    )


class _Entry:
    """One dispatchable route entry in registration order."""

    __slots__ = (
        "candidate",
        "form_limits",
        "handle",
        "included_router",
        "is_api_route_context",
        "is_exact_api_route",
        "is_mount",
        "key",
        "path_format",
        "path_regex",
        "route",
    )

    def __init__(
        self,
        route: BaseRoute,
        key: _Key,
        *,
        included_router: Any = None,
        candidate: Any = None,
        form_limits: tuple[Any, ...] = (),
        path_regex: Any = None,
        path_format: str | None = None,
        is_api_route_context: bool = False,
        handle: Any = None,
    ) -> None:
        self.route = route
        self.key = key
        self.included_router = included_router
        self.candidate = candidate
        self.form_limits = form_limits
        self.is_exact_api_route = (
            _FASTAPI_HAS_OWN_APP and included_router is None and type(route) is APIRoute
        )
        self.is_api_route_context = is_api_route_context
        self.is_mount = isinstance(route, Mount)
        self.path_regex = (
            getattr(route, "path_regex", None)
            if path_regex is None and self.is_exact_api_route
            else path_regex
        )
        self.path_format = (
            getattr(route, "path_format", None) if path_format is None else path_format
        )
        self.handle = route.handle if handle is None else handle


def _flatten_included_candidate(
    candidate: Any,
    included_router: Any,
    entries: list[_Entry],
    snapshots: list[_Snapshot],
    seen_routers: set[int],
    active_routers: set[int],
    *,
    form_limits: tuple[Any, ...],
    max_body_size: int | None,
) -> None:
    if _is_plain_included_router(candidate):
        _flatten_included(
            candidate,
            entries,
            snapshots,
            seen_routers,
            active_routers,
            form_limits=form_limits,
        )
        return
    if _IncludedRouterType is not None and isinstance(candidate, _IncludedRouterType):
        # Custom APIRouter subclass: keep unflattened so its matches/handle run.
        entries.append(_Entry(candidate, ()))
        return
    if _APIRouteCandidateType is not None and isinstance(
        candidate, _APIRouteCandidateType
    ):
        path_regex, path_format, _ = candidate.compiled_path
        entries.append(
            _Entry(
                candidate.original_route,
                _path_key(path_format),
                included_router=included_router,
                candidate=candidate,
                form_limits=form_limits,
                path_regex=path_regex,
                path_format=path_format,
            )
        )
        return
    original_route = candidate.original_route
    if isinstance(original_route, APIRoute):
        key = (
            _path_key(candidate.path_format)
            if getattr(type(original_route), "matches", None) in _REGEX_MATCHERS
            else ()
        )
        entries.append(
            _Entry(
                original_route,
                key,
                included_router=included_router,
                candidate=candidate,
                form_limits=form_limits,
                path_format=candidate.path_format,
                is_api_route_context=True,
            )
        )
        return
    route = candidate.starlette_route or original_route
    handle = (
        _wrap_app_with_body_limit(route.handle, max_body_size)
        if _wrap_app_with_body_limit is not None
        else route.handle
    )
    entries.append(
        _Entry(
            route,
            _route_key(route),
            included_router=included_router,
            candidate=candidate,
            form_limits=form_limits,
            path_format=(
                getattr(candidate.starlette_route, "path_format", None)
                or candidate.path_format
            ),
            handle=handle,
        )
    )


def _flatten_routes(
    routes: Sequence[BaseRoute],
    entries: list[_Entry],
    snapshots: list[_Snapshot],
    seen_routers: set[int],
    active_routers: set[int],
    *,
    form_limits: tuple[Any, ...] = (),
    included_router: Any = None,
) -> None:
    """Flatten plain FastAPI ``_IncludedRouter`` entries in registration order."""
    if included_router is None:
        for route in routes:
            if _is_plain_included_router(route):
                _flatten_included(
                    route,
                    entries,
                    snapshots,
                    seen_routers,
                    active_routers,
                    form_limits=form_limits,
                )
            else:
                entries.append(_Entry(route, _route_key(route)))
        return

    # Included router: snapshot original_router.routes and flatten candidates.
    orig_router = included_router.original_router
    orig_routes = orig_router.routes
    router_id = id(orig_router)
    if router_id not in seen_routers:
        seen_routers.add(router_id)
        snapshots.append(
            (orig_router, orig_routes, len(orig_routes), tuple(orig_routes))
        )
    if router_id in active_routers:
        return
    active_routers.add(router_id)
    try:
        inc_limits = included_router.include_context.form_limits
        next_limits = (*form_limits, inc_limits) if inc_limits else form_limits
        max_body_size = included_router.include_context.max_body_size
        for candidate in included_router.effective_candidates():
            _flatten_included_candidate(
                candidate,
                included_router,
                entries,
                snapshots,
                seen_routers,
                active_routers,
                form_limits=next_limits,
                max_body_size=max_body_size,
            )
    finally:
        active_routers.discard(router_id)


def _flatten_included(
    inc: Any,
    entries: list[_Entry],
    snapshots: list[_Snapshot],
    seen_routers: set[int],
    active_routers: set[int],
    *,
    form_limits: tuple[Any, ...],
) -> None:
    _flatten_routes(
        inc.original_router.routes,
        entries,
        snapshots,
        seen_routers,
        active_routers,
        form_limits=form_limits,
        included_router=inc,
    )


class _Node:
    __slots__ = ("children", "entries", "routes")

    def __init__(self) -> None:
        self.children: dict[str, _Node] = {}
        self.entries: tuple[_Entry, ...] = ()
        self.routes: tuple[BaseRoute, ...] = ()


class RouteIndex:
    """Leading-literal-segment trie over a router's routes (order-preserving)."""

    def __init__(self, routes: Sequence[BaseRoute]) -> None:
        self._source = routes
        self._size = len(routes)
        self._all: tuple[BaseRoute, ...] = tuple(routes)
        entries: list[_Entry] = []
        snapshots: list[_Snapshot] = []
        _flatten_routes(routes, entries, snapshots, set(), set())
        self._entries: tuple[_Entry, ...] = tuple(entries)
        self._all_routes: tuple[BaseRoute, ...] = tuple(e.route for e in entries)
        self._snapshots: tuple[_Snapshot, ...] = tuple(snapshots)
        self._root = _Node()
        prefixes: dict[_Key, _Node] = {(): self._root}
        for entry in entries:
            key = entry.key
            node = self._root
            for depth in range(1, len(key) + 1):
                prefix = key[:depth]
                child = prefixes.get(prefix)
                if child is None:
                    child = prefixes[prefix] = _Node()
                    node.children[prefix[-1]] = child
                node = child
        # A node's candidates: every route whose key is a prefix of the node's
        # path (equal included), in registration order.
        for prefix, node in prefixes.items():
            matched = tuple(
                entry for entry in entries if entry.key == prefix[: len(entry.key)]
            )
            node.entries = matched
            node.routes = tuple(entry.route for entry in matched)

    def is_current(self, routes: Sequence[BaseRoute]) -> bool:
        # Identity of every element, not just the length: an in-place edit
        # that keeps the size (``routes[:] = saved``, a swapped route) must
        # rebuild too. ~1 µs per 100 routes, done in C.
        if (
            routes is not self._source
            or len(routes) != self._size
            or not all(map(operator.is_, routes, self._all))
        ):
            return False
        for snap_router, snap_routes, snap_size, snap_all in self._snapshots:
            cur_routes = snap_router.routes
            if (
                cur_routes is not snap_routes
                or len(cur_routes) != snap_size
                or not all(map(operator.is_, cur_routes, snap_all))
            ):
                return False
        return True

    def _entries_for(self, route_path: str) -> tuple[_Entry, ...]:
        if not route_path.startswith("/"):
            return self._entries
        node = self._root
        for segment in route_path[1:].split("/", MAX_DEPTH)[:MAX_DEPTH]:
            child = node.children.get(segment)
            if child is None:
                break
            node = child
        return node.entries

    def candidates(self, route_path: str) -> tuple[BaseRoute, ...]:
        """Routes that may match ``route_path``, in registration order."""
        if not route_path.startswith("/"):
            return self._all_routes
        node = self._root
        for segment in route_path[1:].split("/", MAX_DEPTH)[:MAX_DEPTH]:
            child = node.children.get(segment)
            if child is None:
                break
            node = child
        return node.routes

    @property
    def bucket_sizes(self) -> dict[str, int]:
        """Candidate count per indexed prefix (``"/api/v1/orgs"`` -> n)."""
        sizes: dict[str, int] = {}
        stack: list[tuple[str, _Node]] = [("", self._root)]
        while stack:
            path, node = stack.pop()
            sizes[path or "/*"] = len(node.routes)
            stack.extend(
                (f"{path}/{seg}", child) for seg, child in node.children.items()
            )
        return sizes


def _match_entry(
    entry: _Entry, scope: Scope, route_path: str, is_http: bool
) -> tuple[Match, Scope, Any]:
    """Match ``entry`` against ``scope``; returns ``(match, child_scope, context)``."""
    inc = entry.included_router
    if inc is None:
        if entry.is_exact_api_route and entry.path_regex is not None:
            if not is_http or not (path_match := entry.path_regex.match(route_path)):
                return Match.NONE, {}, None
            if _match_api_route is None:
                raise RuntimeError("FastAPI _match_api_route missing on APIRouter.app")
            match, child_scope = _match_api_route(entry.route, scope, path_match)
            child_scope["route"] = entry.route
            return match, child_scope, None
        match, child_scope = entry.route.matches(scope)
        return match, child_scope, None

    candidate = entry.candidate
    if entry.path_regex is not None:
        if not is_http or not (path_match := entry.path_regex.match(route_path)):
            return Match.NONE, {}, None
        if _match_api_route is None:
            raise RuntimeError("FastAPI _match_api_route missing for APIRouteCandidate")
        route_context = inc._get_api_route_context(candidate)
        match, child_scope = _match_api_route(route_context, scope, path_match)
        child_scope["route"] = entry.route
        return match, child_scope, route_context

    if entry.is_api_route_context:
        if _get_fastapi_scope is None or _restore_fastapi_scope_key is None:
            raise RuntimeError("FastAPI scope helpers missing for route context")
        fastapi_scope = _get_fastapi_scope(scope)
        previous_context = fastapi_scope.get(
            _FASTAPI_EFFECTIVE_ROUTE_CONTEXT_KEY, _FASTAPI_SCOPE_MISSING
        )
        fastapi_scope[_FASTAPI_EFFECTIVE_ROUTE_CONTEXT_KEY] = candidate
        try:
            match, child_scope = entry.route.matches(scope)
        finally:
            _restore_fastapi_scope_key(
                scope, _FASTAPI_EFFECTIVE_ROUTE_CONTEXT_KEY, previous_context
            )
        return match, child_scope, candidate

    match, child_scope = candidate.matches(scope)
    return match, child_scope, candidate


def _emit_redirect_telemetry(
    scope: Scope,
    entry: _Entry,
    matched_context: Any,
    redirect_scope: Scope,
    child_scope: Scope,
) -> None:
    if _route_selected is None:
        raise RuntimeError("FastAPI _route_selected helper missing")
    if matched_context is not None or entry.included_router is not None:
        _route_selected(scope=scope, path=entry.path_format)
        return
    telemetry_route: Any = entry.route
    while (
        _IncludedRouterType is not None
        and _pop_included_match is not None
        and isinstance(telemetry_route, _IncludedRouterType)
    ):
        _, child_scope, matched_route, inner_context = _pop_included_match(
            child_scope
        ) or telemetry_route._match(redirect_scope)
        telemetry_route = (
            inner_context.starlette_route or inner_context
            if inner_context is not None
            else matched_route
        )
    _route_selected(scope=scope, path=getattr(telemetry_route, "path_format", None))


async def _handle_entry(
    entry: _Entry,
    scope: Scope,
    child_scope: Scope,
    route_context: Any,
    receive: Receive,
    send: Send,
    *,
    is_fastapi_app: bool,
) -> None:
    if not is_fastapi_app:
        scope["route"] = entry.route
        scope.update(child_scope)
        await entry.handle(scope, receive, send)
        return

    if entry.form_limits and _apply_router_form_limits is not None:
        for limits in entry.form_limits:
            _apply_router_form_limits(scope, limits)
    if _update_scope is not None:
        _update_scope(scope, child_scope)
    else:
        scope.update(child_scope)
    if _route_selected is not None:
        _route_selected(
            scope=scope,
            path=entry.path_format,
            mount=entry.is_mount,
        )
    if entry.included_router is not None and _get_fastapi_scope is not None:
        fastapi_scope = _get_fastapi_scope(scope)
        fastapi_scope[_FASTAPI_INCLUDED_ROUTER_KEY] = entry.included_router
        if route_context is not None:
            fastapi_scope[_FASTAPI_EFFECTIVE_ROUTE_CONTEXT_KEY] = route_context
            if entry.path_regex is not None or entry.is_api_route_context:
                scope["route"] = entry.route
                await entry.route.handle(scope, receive, send)
                return
    await entry.handle(scope, receive, send)


class IndexedDispatch:
    """Drop-in for ``Router.app`` / ``APIRouter.app`` using :class:`RouteIndex`.

    Mirrors :meth:`starlette.routing.Router.app` (on FastAPI <0.163) and
    :meth:`fastapi.routing.APIRouter.app` (on FastAPI >=0.163) step for step.
    """

    def __init__(self, router: Router) -> None:
        self.router = router
        self._is_fastapi_app = (
            _FASTAPI_HAS_OWN_APP
            and getattr(router.middleware_stack, "__func__", None) is APIRouter.app
        )
        self._match_low_priority: Callable[..., Any] | None = (
            getattr(router, "_match_low_priority", None)
            if self._is_fastapi_app
            else None
        )
        self._index = RouteIndex(router.routes)

    @property
    def index(self) -> RouteIndex:
        routes = self.router.routes
        if not self._index.is_current(routes):
            self._index = RouteIndex(routes)
            # Routes added after startup hand their response to a durable
            # idempotency claim too (create_app wrapped only the first set).
            install_durable_capture(routes)
        return self._index

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:  # noqa: C901
        router = self.router
        assert scope["type"] in ("http", "websocket", "lifespan")  # noqa: S101 - type narrowing of an invariant
        is_fastapi_app = self._is_fastapi_app
        if is_fastapi_app and _apply_router_form_limits is not None:
            form_limits = getattr(router, "form_limits", None)
            if form_limits:
                _apply_router_form_limits(scope, form_limits)
        if "router" not in scope:
            scope["router"] = router
        if scope["type"] == "lifespan":
            await router.lifespan(scope, receive, send)
            return

        is_http = scope["type"] == "http"
        index = self.index
        route_path = _route_path(scope)
        partial: tuple[_Entry, Scope, Any] | None = None
        for entry in index._entries_for(route_path):
            match, child_scope, route_context = _match_entry(
                entry, scope, route_path, is_http
            )
            if match == Match.FULL:
                await _handle_entry(
                    entry,
                    scope,
                    child_scope,
                    route_context,
                    receive,
                    send,
                    is_fastapi_app=is_fastapi_app,
                )
                return
            if match == Match.PARTIAL and (
                partial is None
                or (
                    _prefer_partial_match is not None
                    and is_fastapi_app
                    and _prefer_partial_match(scope, child_scope, partial[1])
                )
            ):
                partial = (entry, child_scope, route_context)

        if partial is not None:
            entry, child_scope, route_context = partial
            await _handle_entry(
                entry,
                scope,
                child_scope,
                route_context,
                receive,
                send,
                is_fastapi_app=is_fastapi_app,
            )
            return

        if is_http and router.redirect_slashes and route_path != "/":
            redirect_scope = dict(scope)
            if route_path.endswith("/"):
                redirect_scope["path"] = redirect_scope["path"].rstrip("/")
            else:
                redirect_scope["path"] = redirect_scope["path"] + "/"
            redirect_route_path = _route_path(redirect_scope)
            for entry in index._entries_for(redirect_route_path):
                match, child_scope, matched_context = _match_entry(
                    entry, redirect_scope, redirect_route_path, True
                )
                if match != Match.NONE:
                    if (
                        is_fastapi_app
                        and _route_selected is not None
                        and scope.get("fastapi.telemetry") is not None
                    ):
                        _emit_redirect_telemetry(
                            scope, entry, matched_context, redirect_scope, child_scope
                        )
                    response = RedirectResponse(url=str(URL(scope=redirect_scope)))
                    await response(scope, receive, send)
                    return

        if self._match_low_priority is not None:
            (
                low_priority_match,
                low_priority_scope,
                low_priority_route,
                low_priority_context,
            ) = self._match_low_priority(scope)
            if low_priority_match != Match.NONE and low_priority_route is not None:
                if _update_scope is not None:
                    _update_scope(scope, low_priority_scope)
                else:
                    scope.update(low_priority_scope)
                if _route_selected is not None:
                    _route_selected(
                        scope=scope,
                        path=getattr(
                            low_priority_context or low_priority_route,
                            "path_format",
                            None,
                        ),
                    )
                if low_priority_context is not None and _get_fastapi_scope is not None:
                    _get_fastapi_scope(scope)[_FASTAPI_EFFECTIVE_ROUTE_CONTEXT_KEY] = (
                        low_priority_context
                    )
                    original_route = low_priority_context.original_route
                    if isinstance(original_route, APIRoute):
                        scope["route"] = original_route
                        await original_route.handle(scope, receive, send)
                        return
                    await low_priority_context.app(scope, receive, send)
                else:
                    await low_priority_route.handle(scope, receive, send)
                return

        await router.default(scope, receive, send)


def _route_path(scope: Scope) -> str:
    # Same as starlette._utils.get_route_path (kept local: private module).
    path: str = scope["path"]
    root_path = scope.get("root_path", "")
    if not root_path or not path.startswith(root_path):
        return path
    if path == root_path:
        return ""
    if path[len(root_path)] == "/":
        return path[len(root_path) :]
    return path


def install_route_index(router: Router) -> bool:
    """Route ``router`` through :class:`IndexedDispatch`.

    Only when the router has no router-level middleware (its
    ``middleware_stack`` is still its own ``app``); returns whether it was
    installed. Idempotent.
    """
    stack = router.middleware_stack
    if isinstance(stack, IndexedDispatch):
        return True
    if getattr(stack, "__func__", None) not in _DEFAULT_ROUTER_APPS or (
        getattr(stack, "__self__", None) is not router
    ):
        logger.info("route index not installed: router has its own middleware")
        return False
    router.middleware_stack = IndexedDispatch(router)
    return True


__all__ = ["IndexedDispatch", "RouteIndex", "install_route_index"]
