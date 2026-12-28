"""``sandloom dev reset``, ``down``, ``prune``, and ``logs``."""

from __future__ import annotations

import contextlib
import time
from pathlib import Path

from sandloom.core.cli import stack_service as _stack
from sandloom.core.cli.dev import ports as _ports
from sandloom.core.cli.dev import services as _services
from sandloom.core.cli.dev.context import (
    STALE_TEST_DAYS,
    STATE_COMPOSE,
    STATE_ENV,
    Context,
    DevError,
    live_run,
    other_active,
    stack_service,
    stored_external,
    write_state_env,
)
from sandloom.core.cli.dev.external import _owned_external, dev_mark
from sandloom.core.cli.dev.state import (
    CheckoutRow,
    State,
    load_registry,
    load_state,
    save_registry,
    save_state,
)

# --------------------------------------------------------------------------- #
# reset / down / prune / logs
# --------------------------------------------------------------------------- #


def _own_users(ctx: Context, state: State, row: CheckoutRow) -> list[str]:
    users = []
    with contextlib.suppress(Exception):
        n = _services.sessions(ctx.postgres(state), [row.database]).get(row.database, 0)
        if n:
            users.append(f"{n} session(s) on {row.database}")
    run_ = live_run(Path(row.path))
    if run_:
        users.append(f"`sandloom dev run` at {run_.get('url')} (pid {run_.get('pid')})")
    return users


def _flush(keyed: _stack.KeyedServer, row: CheckoutRow) -> None:
    stack_service().flush(keyed, row.indexes)


def _require_state(ctx: Context) -> State:
    state = load_state(ctx.state_dir)
    if state is not None and state.is_external:
        return state
    if state is None or len(state.ports) < len(_ports.services(stack_service())):
        raise DevError(
            "no dev services for this repository: run `uv run sandloom dev up`"
        )
    return state


def reset(ctx: Context, *, force: bool) -> int:
    with ctx.repo_lock("sandloom dev reset"), ctx.checkout_lock(ctx.root):
        state = _require_state(ctx)
        row = state.checkouts.get(str(ctx.root))
        if row is None:
            raise DevError(
                "this checkout has no database yet: run `uv run sandloom dev up`"
            )
        # The server to flush is named before the database is dropped: a state
        # that names none stops here, not after a half reset.
        # The server to flush is named before the database is dropped: a state
        # that names none stops here, not after a half reset.
        keyed = ctx.keyed(state)
        users = _own_users(ctx, state, row)
        if users and not force:
            raise DevError(
                f"not resetting {row.database}: in use ({'; '.join(users)}). "
                "Stop them, or add --force"
            )
        pg = ctx.postgres(state)
        if not _owned_external(ctx, state, row):
            raise DevError(
                f"not resetting {row.database} on your PostgreSQL at {pg.address}: "
                "`sandloom dev` did not create it for this checkout (it carries no "
                "mark). Run `uv run sandloom dev up` first (it marks the database "
                "an earlier build created), or drop it yourself"
            )
        _services.drop_database(pg, row.database)
        _services.ensure_database(pg, row.database)
        if state.is_external:
            _services.mark_database(pg, row.database, dev_mark(row))
        _flush(keyed, row)
    ctx.say(
        f"reset {row.database} and {stack_service().label} indexes {row.cache_index}, "
        f"{row.broker_index}; next: uv run sandloom migrate upgrade-all --apply"
    )
    return 0


def _confirm_volumes(ctx: Context, state: State, *, force: bool) -> None:
    if ctx.interactive:
        try:
            typed = input(
                f"This deletes every database of {state.project} (all checkouts). "
                f"Type the project name to confirm: "
            )
        except EOFError:
            typed = ""
        if typed.strip() != state.project:
            raise DevError("not confirmed; nothing was deleted")
        return
    if not force:
        raise DevError(
            "--volumes deletes every checkout's data: confirm at a terminal, or add "
            "--force"
        )


def _down_refusal(ctx: Context, state: State, *, all_: bool, force: bool) -> str | None:
    """Why ``down`` must not stop the services now (``None``: it may)."""
    if not all_:
        reasons = []
        others = other_active(ctx, state)
        if others:
            reasons.append(
                "other checkouts used the services in the last 24 h: "
                + ", ".join(others)
            )
        with contextlib.suppress(Exception):
            held = _services.advisory_holders(ctx.postgres(state, test=True))
            if held:
                reasons.append(f"{held} test run(s) hold a test database")
        if reasons:
            return (
                "not stopping the services: "
                + "; ".join(reasons)
                + ". `uv run sandloom dev down --all` stops them anyway"
            )
    if force:
        return None
    rows = (
        list(state.checkouts.values())
        if all_
        else [r for p, r in state.checkouts.items() if p == str(ctx.root)]
    )
    users = [u for row in rows for u in _own_users(ctx, state, row)]
    if users:
        return (
            f"not stopping the services: in use ({'; '.join(users)}). Stop them, "
            "or add --force"
        )
    return None


def _forget(ctx: Context, state: State) -> None:
    """After ``down --volumes``: no ports, no state (the data is gone)."""
    registry = load_registry(ctx.home)
    for port, owner in list(registry.items()):
        if owner == state.repository:
            registry.pop(port)
    save_registry(ctx.home, registry)
    for name in ("dev.json", STATE_ENV, STATE_COMPOSE):
        with contextlib.suppress(FileNotFoundError):
            (ctx.state_dir / name).unlink()


def down(ctx: Context, *, all_: bool, volumes: bool, force: bool) -> int:
    if volumes and not all_:
        raise DevError("--volumes deletes every checkout's data: it needs --all")
    if stored_external(ctx):
        ctx.say(
            f"your own PostgreSQL and {stack_service().label} run this app: nothing "
            "to stop. Stop them the way you started them (brew services stop …)"
        )
        return 0
    machine = ctx.machine_lock() if volumes else contextlib.nullcontext()
    with machine, ctx.repo_lock("sandloom dev down"):
        state = _require_state(ctx)
        refusal = _down_refusal(ctx, state, all_=all_, force=force)
        if refusal:
            raise DevError(refusal)
        if volumes:
            _confirm_volumes(ctx, state, force=force)
        write_state_env(ctx, state)
        args = ["down", *(["--volumes"] if volumes else [])]
        # Compose's own progress ("Container … Removing") only when asked.
        proc = ctx.compose(state).run(*args, capture=not ctx.verbose)
        if proc.returncode != 0:
            detail = ((proc.stderr or "") + (proc.stdout or "")).strip().splitlines()
            raise DevError(
                f"`docker compose down` failed (exit {proc.returncode})"
                + (f": {detail[-1]}" if detail else "")
                + " (`uv run sandloom dev down --verbose` shows its output)"
            )
        if volumes:
            _forget(ctx, state)
        else:
            state.stopped_at = time.time()
            save_state(ctx.state_dir, state)
    ctx.say(
        f"stopped {state.project}"
        + (" and deleted its data" if volumes else " (the data stays)")
    )
    return 0


def prune(ctx: Context) -> int:
    removed: list[str] = []
    with ctx.machine_lock():
        known = load_state(ctx.state_dir)
        if known is not None and known.is_external:
            # An earlier build's state names no keyed server: stop here, before
            # any pass touches the registry or drops a database (the
            # test-database pass reaches the person's PostgreSQL without a row).
            ctx.keyed(known)
        registry = load_registry(ctx.home)
        stale_ports = [p for p, owner in registry.items() if not Path(owner).exists()]
        for port in stale_ports:
            registry.pop(port)
        if stale_ports:
            save_registry(ctx.home, registry)
            removed.append(f"{len(stale_ports)} port(s) of repositories that are gone")
        with ctx.repo_lock("sandloom dev prune"):
            state = load_state(ctx.state_dir)
            if state is not None and (
                state.is_external
                or len(state.ports) == len(_ports.services(stack_service()))
            ):
                removed += _prune_checkouts(ctx, state)
                removed += _prune_test_databases(ctx, state)
                save_state(ctx.state_dir, state)
    ctx.say("pruned: " + ("; ".join(removed) if removed else "nothing"))
    return 0


def _prune_checkouts(ctx: Context, state: State) -> list[str]:
    out = []
    for path, row in list(state.checkouts.items()):
        if Path(path).exists():
            continue
        try:
            if not _owned_external(ctx, state, row):
                ctx.warn(
                    f"kept {row.database} of {path}: `sandloom dev` did not create "
                    "it (no mark on your PostgreSQL); drop it yourself if it is "
                    "unused"
                )
                del state.checkouts[path]
                continue
            keyed = ctx.keyed(state)  # named before anything is dropped
            _services.drop_database(ctx.postgres(state), row.database)
            _flush(keyed, row)
        except ctx.errors() as exc:  # the services are down
            ctx.warn(f"kept {row.database} of {path}: the services are down ({exc})")
            continue
        del state.checkouts[path]
        out.append(f"database {row.database} of the removed checkout {path}")
    return out


def _prune_test_databases(ctx: Context, state: State) -> list[str]:
    from sandloom.core.testing import resources  # noqa: PLC0415 - cold: only `dev prune` needs the test harness

    url = ctx.postgres(state, test=True).url("postgres", driver="postgresql")
    try:
        found = resources.scan_databases(url)
    except ctx.errors() as exc:  # the test server is down
        ctx.warn(f"test databases not pruned: the test server is down ({exc})")
        return []
    now = time.time()
    out = []
    for resource in found:
        if not resource.name.startswith("sandloom_test_"):
            continue
        prune_it, _ = resources.verdict(resource, now=now, max_age_days=STALE_TEST_DAYS)
        if prune_it and resources.prune(url, resource):
            out.append(f"test database {resource.name}")
    return out


def logs(ctx: Context, *, service: str | None, follow: bool) -> int:
    state = _require_state(ctx)
    if state.is_external:
        ctx.say(
            f"your own PostgreSQL and {stack_service().label} run this app: their "
            "logs are where you started them (brew services info …)"
        )
        return 0
    write_state_env(ctx, state)
    args = ["logs", *(["-f"] if follow else []), *([service] if service else [])]
    return ctx.compose(state).run(*args).returncode
