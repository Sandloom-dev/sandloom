"""``sandloom dev status``: service health, ports, URLs, and checkout summary."""

from __future__ import annotations

import contextlib
import json
import time
from pathlib import Path
from typing import Any

from sandloom.core.cli.dev import envfile as _envfile
from sandloom.core.cli.dev import ports as _ports
from sandloom.core.cli.dev import services as _services
from sandloom.core.cli.dev.context import (
    STATE_COMPOSE,
    Context,
    checkout_urls,
    keyed_problem,
    live_run,
    row_selection,
    stack_service,
    test_urls,
    write_state_env,
)
from sandloom.core.cli.dev.state import DOCKER, EXTERNAL, State, load_state
from sandloom.core.cli.dev.up import _probe

# --------------------------------------------------------------------------- #
# status
# --------------------------------------------------------------------------- #


def status_data(ctx: Context) -> dict[str, Any]:
    state = load_state(ctx.state_dir)
    data: dict[str, Any] = {
        "repository": str(ctx.identity.repository),
        "checkout": str(ctx.root),
        "state": str(ctx.state_dir),
        "up": False,
        "services_mode": state.services if state is not None else DOCKER,
    }
    if state is not None and state.is_external:
        pg, keyed = ctx.postgres(state), ctx.keyed(state)
        services: dict[str, Any] = {}
        for name, address, problem in (
            ("postgres", pg.address, _services.pg_ready(pg)),
            (stack_service().name, keyed.address, keyed_problem(keyed)),
        ):
            services[name] = {
                "address": address,
                "reachable": problem is None,
                **({"problem": problem} if problem else {}),
            }
        data["services"] = services
        data["up"] = all(s["reachable"] for s in services.values())
        _checkout_status(ctx, state, data)
        return data
    if state is None or len(state.ports) < len(_ports.services(stack_service())):
        data["hint"] = "run `uv run sandloom dev up`"
        return data
    data["project"] = state.project
    states: dict[str, str] = {}
    with contextlib.suppress(Exception):
        if (ctx.state_dir / STATE_COMPOSE).is_file():
            write_state_env(ctx, state)
            states = ctx.compose(state).states()
    services = {}
    for service, port in state.ports.items():
        running = states.get(service, "absent")
        problem = _probe(ctx, state, service) if running == "running" else running
        services[service] = {
            "port": port,
            "state": running,
            "reachable": problem is None,
            **({"problem": problem} if problem else {}),
        }
    data["services"] = services
    data["up"] = all(s["reachable"] for s in services.values())
    _checkout_status(ctx, state, data)
    return data


def _checkout_status(ctx: Context, state: State, data: dict[str, Any]) -> None:
    """This checkout's database, URLs and live run; the other checkouts."""
    row = state.checkouts.get(str(ctx.root))
    if row is not None:
        data["database"] = row.database
        data["kv_indexes"] = list(row.indexes)
        selection = row_selection(ctx, row)
        data["urls"] = checkout_urls(ctx, state, row, selection)
        data["test_urls"] = test_urls(ctx, state, row, selection)
        data["gui_url"] = ctx.postgres(state).url(row.database, driver="postgresql")
        run = live_run(ctx.root)
        if run:
            data["run"] = {"pid": run.get("pid"), "url": run.get("url")}
        try:
            block = _envfile.read_block((ctx.root / ".env").read_text(encoding="utf-8"))
        except OSError:
            block = {}
        drift = _envfile.exported_drift(block, dict(ctx.environ))
        if drift:
            data["exported_overrides"] = drift
    else:
        data["hint"] = "this checkout has no database yet: run `uv run sandloom dev up`"
    data["other_checkouts"] = [
        {
            "path": path,
            "database": r.database,
            "last_up": r.last_up,
            "exists": Path(path).exists(),
        }
        for path, r in sorted(state.checkouts.items())
        if path != str(ctx.root)
    ]


def status(ctx: Context, *, as_json: bool) -> int:
    data = status_data(ctx)
    if as_json:
        ctx.say(json.dumps(data, indent=2, sort_keys=True))
        return 0
    if data["services_mode"] == EXTERNAL:
        lines = [
            f"your own PostgreSQL and {stack_service().label} ({data['repository']})"
        ]
        for name, svc in data["services"].items():
            mark = (
                ctx.style.green("ok")
                if svc["reachable"]
                else ctx.style.red(f"NOT reachable: {svc.get('problem')}")
            )
            lines.append(f"  {name:14} {svc['address']:21} {mark}")
        _say_checkout_status(ctx, data, lines)
        return 0
    if "project" not in data:
        ctx.say(f"no dev services for this repository yet: {data.get('hint')}")
        return 0
    lines = [f"compose project {data['project']} ({data['repository']})"]
    for name, svc in data["services"].items():
        mark = (
            ctx.style.green("ok")
            if svc["reachable"]
            else ctx.style.red(f"NOT reachable: {svc.get('problem')}")
        )
        lines.append(f"  {name:14} {ctx.host}:{svc['port']:<6} {svc['state']:9} {mark}")
    _say_checkout_status(ctx, data, lines)
    return 0


def _say_checkout_status(ctx: Context, data: dict[str, Any], lines: list[str]) -> None:
    if "urls" in data:
        lines.append(f"this checkout ({data['checkout']}): database {data['database']}")
        for key, value in data["urls"].items():
            lines.append(f"  {key}={value}")
        lines.append(f"  GUI: {data['gui_url']}")
        if "run" in data:
            lines.append(f"  dev run: {data['run']['url']} (pid {data['run']['pid']})")
    else:
        lines.append(data.get("hint", ""))
    lines.extend(
        f"warning: {key} is exported in this shell and differs from .env: "
        "the exported value wins"
        for key in data.get("exported_overrides", [])
    )
    others = data["other_checkouts"]
    if others:
        lines.append("other checkouts on these services:")
        now = time.time()
        for other in others:
            age = (now - other["last_up"]) / 3600
            gone = "" if other["exists"] else " (gone: `uv run sandloom dev prune`)"
            lines.append(
                f"  {other['path']}  {other['database']}  up {age:.0f}h ago{gone}"
            )
    ctx.say("\n".join(lines))
