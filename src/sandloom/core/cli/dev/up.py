"""``sandloom dev up``: Docker Compose reconciliation, port assignment, and startup."""

from __future__ import annotations

import contextlib
import time
from collections.abc import Mapping
from pathlib import Path

from sandloom.core.cli.dev import context as _context
from sandloom.core.cli.dev import docker as _docker
from sandloom.core.cli.dev import ports as _ports
from sandloom.core.cli.dev import process as _process
from sandloom.core.cli.dev import services as _services
from sandloom.core.cli.dev.context import (
    DOCKER_PORT_HOLDERS,
    STATE_COMPOSE,
    STOPPING_SECONDS,
    Context,
    DevError,
    UpOptions,
    _checkout_locks,
    _confirm,
    _own_database_url,
    _print_summary,
    _sha,
    checkout_row,
    keyed_problem,
    other_active,
    stack_service,
    stored_external,
    write_state_env,
)
from sandloom.core.cli.dev.external import up_external
from sandloom.core.cli.dev.identity import COMPOSE_FILE
from sandloom.core.cli.dev.state import (
    DOCKER,
    EXTERNAL,
    State,
    atomic_write,
    load_registry,
    load_state,
    save_registry,
    save_state,
)


def _legacy_name(ctx: Context) -> str | None:
    """An existing ``name: <app>-dev`` project started from this checkout."""
    name = f"{ctx.identity.slug}-dev"
    workdirs = _docker.legacy_projects(name, ctx.environ)
    deploy = str(ctx.root / "deploy")
    return name if deploy in workdirs else None


def reconcile(ctx: Context, state: State | None, options: UpOptions) -> State:
    """``state`` made to fit this repository (new, copied, moved, legacy);
    the compose project's (Docker) services from now on."""
    found = _reconcile(ctx, state, options)
    found.services = DOCKER
    return found


def _reconcile(ctx: Context, state: State | None, options: UpOptions) -> State:
    identity = ctx.identity
    fresh = State(
        repository=str(identity.repository),
        project=identity.project,
        machine=identity.machine,
    )
    if state is None:
        legacy = _legacy_name(ctx)
        if legacy and (
            options.adopt
            or _confirm(
                ctx,
                f"containers of the compose project {legacy!r} (from before "
                "`sandloom dev`) hold this app's data; keep using that project?",
            )
        ):
            fresh.project = legacy
            ctx.say(f"adopted the compose project {legacy} (its volumes keep the data)")
        elif legacy:
            ctx.warn(
                f"the old compose project {legacy} still exists; this repository "
                f"now uses {fresh.project}. `uv run sandloom dev up --adopt` (before "
                "the first up) keeps the old data instead"
            )
        return fresh
    if state.repository == str(identity.repository) and state.machine == (
        identity.machine
    ):
        return state
    old = Path(state.repository)
    if old.exists() or state.machine != identity.machine:
        # A copy (`cp -r`) or another machine: a new repository identity.
        ctx.say(
            f"this repository was copied from {old}: it gets its own services "
            f"({fresh.project})"
        )
        return fresh
    if options.adopt or _confirm(
        ctx,
        f"this repository moved from {old}; keep its services and data "
        f"({state.project})?",
    ):
        state.repository = str(identity.repository)
        state.checkouts = {p: r for p, r in state.checkouts.items() if Path(p).exists()}
        ctx.say(f"adopted the services of {old} ({state.project})")
        return state
    ctx.warn(
        f"this repository moved from {old}; it gets new services ({fresh.project}). "
        f"The old project {state.project} keeps its data: `uv run sandloom dev up "
        "--adopt` uses it instead"
    )
    return fresh


def ports_needed(
    ctx: Context, state: State, *, settle: float | None = None
) -> list[str]:
    """Services whose port must be (re)chosen: none yet, or a sticky port
    something else took while that service was down.

    A taken port is checked again for ``settle`` seconds (default
    :data:`PORT_SETTLE_SECONDS`): Docker Desktop releases a published port a
    moment after ``down``. One that Docker's own proxy still holds while our
    containers are just stopping is ours (:func:`_held_for_us`)."""
    missing = [s for s in _ports.services(stack_service()) if s not in state.ports]
    if missing:
        return missing
    write_state_env(ctx, state)
    running: dict[str, str] = {}
    if (ctx.state_dir / STATE_COMPOSE).is_file():
        running = ctx.compose(state).states()
    taken = [
        service
        for service, port in state.ports.items()
        if running.get(service) != "running" and not _ports.port_free(port)
    ]
    wait = _context.PORT_SETTLE_SECONDS if settle is None else settle
    deadline = time.monotonic() + wait
    while taken and time.monotonic() < deadline:
        time.sleep(_context.PORT_SETTLE_STEP)
        taken = [s for s in taken if not _ports.port_free(state.ports[s])]
    return [s for s in taken if not _held_for_us(state, running, state.ports[s])]


def _held_for_us(state: State, running: Mapping[str, str], port: int) -> bool:
    """Whether Docker's own proxy holds ``port`` while this project's
    containers are just stopping (a recent ``dev down``, or a container
    being removed): the port is still ours, not a stranger's."""
    found = _context.port_listener(port)
    if found is None:
        return False
    name = found[0].lower()
    if not (name == "ssh" or name.startswith(DOCKER_PORT_HOLDERS)):
        return False
    stopping = time.time() - state.stopped_at < STOPPING_SECONDS
    return stopping or any(s == "removing" for s in running.values())


def assign_ports(ctx: Context, state: State, services: list[str]) -> bool:
    """Choose ``services``' ports under the machine lock (held by the caller);
    ``True`` when existing ports moved."""
    registry = load_registry(ctx.home)
    moved = bool(state.ports) and any(s in state.ports for s in services)
    keep = {p for s, p in state.ports.items() if s not in services}
    reserved = (
        set(registry) | keep | {state.ports[s] for s in services if s in state.ports}
    )
    chosen = _ports.choose_ports(state.project, services, reserved=reserved)
    for service in services:
        old = state.ports.get(service)
        if old is not None and registry.get(old) == state.repository:
            registry.pop(old, None)
    state.ports.update(chosen)
    for port in state.ports.values():
        registry[port] = state.repository
    save_registry(ctx.home, registry)
    return moved


def registry_stale(ctx: Context, state: State) -> bool:
    """Whether a port of ``state`` is registered to no repository or to one
    that is gone (a moved repository adopted its services): ``dev prune``
    would free it while the services still use it."""
    registry = load_registry(ctx.home)
    for port in state.ports.values():
        owner = registry.get(port)
        if owner != state.repository and (owner is None or not Path(owner).exists()):
            return True
    return False


def reregister_ports(ctx: Context, state: State) -> None:
    """Register ``state``'s ports under its (new) repository path; ports that
    a live repository holds are left alone. Under the machine lock."""
    registry = load_registry(ctx.home)
    for port in state.ports.values():
        owner = registry.get(port)
        if owner is None or not Path(owner).exists():
            registry[port] = state.repository
    save_registry(ctx.home, registry)


def _pull_missing(ctx: Context) -> None:
    """Pull missing images BEFORE the repository lock (a slow pull must not
    block other checkouts)."""
    source = ctx.root / COMPOSE_FILE
    dummy = {
        **ctx.environ,
        "SANDLOOM_DEV_PROJECT": "pull",
        **{var: "1" for var, _ in _ports.services(stack_service()).values()},
    }
    proc = _process.run(
        ["docker", "compose", "-f", str(source), "config", "--images"], env=dummy
    )
    images = proc.stdout.split() if proc.returncode == 0 else []
    missing = _docker.missing_images(images, ctx.environ)
    if missing:
        ctx.say(f"pulling {', '.join(missing)}")
        _docker.pull(missing, ctx.environ)


def _wants_external(ctx: Context, options: UpOptions) -> bool:
    """``--services`` decides, else the stored choice."""
    if options.services not in (None, DOCKER, EXTERNAL):
        raise DevError(f"--services is docker or external, not {options.services!r}")
    if options.services == EXTERNAL or (
        options.services is None and stored_external(ctx)
    ):
        return True
    if options.database_url or options.kv_url:
        raise DevError(
            "--database-url and --kv-url name your own servers: add --services external"
        )
    return False


def up(ctx: Context, options: UpOptions) -> int:
    own = _own_database_url(ctx.root)
    if own:
        raise DevError(
            f"this checkout uses its own database (DATABASE_URL={own} in .env, "
            "outside the sandloom dev block), whose schema comes from the "
            "models: `dev up` starts nothing for it and leaves .env as it is. "
            "Serve the app with `uv run sandloom dev run` (the INFRA in .env "
            "names your servers); to use the dev services instead, remove that line"
        )
    if _wants_external(ctx, options):
        return up_external(ctx, options)
    source = ctx.root / COMPOSE_FILE
    if not source.is_file():
        raise DevError(
            f"no {COMPOSE_FILE} in {ctx.root} (`sandloom new` writes it); "
            "run this in an app's checkout"
        )
    _docker.check_docker(ctx.environ)
    if options.pull:
        _pull_missing(ctx)
    for _ in range(3):
        with ctx.repo_lock("sandloom dev up"):
            state = reconcile(ctx, load_state(ctx.state_dir), options)
            if not ports_needed(ctx, state) and not registry_stale(ctx, state):
                return _finish_up(ctx, state, options)
        # Ports: release the repository lock, take machine then repository.
        with ctx.machine_lock(), ctx.repo_lock("sandloom dev up"):
            state = reconcile(ctx, load_state(ctx.state_dir), options)
            needed = ports_needed(ctx, state, settle=0.0)
            if needed:
                moved = assign_ports(ctx, state, needed)
                save_state(ctx.state_dir, state)
                write_state_env(ctx, state)
                if moved:
                    _rewrite_checkouts(ctx, state, needed)
            elif registry_stale(ctx, state):
                reregister_ports(ctx, state)
                save_state(ctx.state_dir, state)
    raise DevError("the ports kept changing while `sandloom dev up` ran; run it again")


def _rewrite_checkouts(ctx: Context, state: State, services: list[str]) -> None:
    paths = [p for p in state.checkouts if Path(p).is_dir()]
    with _checkout_locks(ctx, paths):
        for path in paths:
            _context.write_checkout_files(ctx, state, state.checkouts[path])
    ctx.warn(
        f"{', '.join(services)} moved to a new port (the old one was taken while "
        "the services were down); the .env block and .env.test.local of every "
        "checkout were rewritten. Restart running app servers."
    )


def _apply_compose_file(ctx: Context, state: State, options: UpOptions) -> bool:
    """Bring the CLI's copy of the compose file up to date when that is safe;
    ``True`` when it changed."""
    source = (ctx.root / COMPOSE_FILE).read_text(encoding="utf-8")
    ours = ctx.state_dir / STATE_COMPOSE
    current = ours.read_text(encoding="utf-8") if ours.is_file() else None
    if current is not None and _same_services(current, source):
        source = current  # another app of this repository: same services
        state.compose_sha = _sha(source)
        return False
    running = (
        any(s == "running" for s in ctx.compose(state).states().values())
        if current is not None
        else False
    )
    if running and not options.recreate:
        ctx.warn(
            f"{COMPOSE_FILE} of this checkout differs from the configuration the "
            "running services use (another branch changed it?); not applied. "
            "`uv run sandloom dev up --recreate` applies it"
        )
        return False
    if running:
        busy = _sessions_of_others(ctx, state)
        if busy and not options.force:
            raise DevError(
                "not recreating the services: other checkouts use them ("
                + "; ".join(busy)
                + "). Add --force to recreate them anyway"
            )
    atomic_write(ours, source)
    state.compose_sha = _sha(source)
    return current is not None  # the first copy is not a change


def _same_services(first: str, second: str) -> bool:
    """Two compose files that differ only in ``POSTGRES_DB`` (the app name:
    two apps of one repository) start the same services."""

    def key(text: str) -> list[str]:
        return [ln for ln in text.splitlines() if "POSTGRES_DB:" not in ln]

    return key(first) == key(second)


def _sessions_of_others(ctx: Context, state: State) -> list[str]:
    """Who else is connected (other checkouts' databases, keyed-server clients)."""
    stack = stack_service()
    busy: list[str] = []
    own = state.checkouts.get(str(ctx.root))
    own_db = own.database if own else ctx.identity.database
    with contextlib.suppress(Exception):
        counts = _services.sessions(ctx.postgres(state))
        busy += [f"{n} session(s) on {db}" for db, n in counts.items() if db != own_db]
    with contextlib.suppress(Exception):
        tests = _services.sessions(ctx.postgres(state, test=True))
        busy += [f"{n} session(s) on test database {db}" for db, n in tests.items()]
    with contextlib.suppress(Exception):
        others = {
            i
            for path, row in state.checkouts.items()
            if path != str(ctx.root)
            for i in row.indexes
        }
        if others:
            server = stack.server(ctx.host, state.ports[stack.name])
            n = stack.clients(server, others)
            if n:
                busy.append(f"{n} {stack.label} client(s) of other checkouts")
    with contextlib.suppress(Exception):
        n = stack.clients(stack.server(ctx.host, state.ports[stack.test_name]))
        if n:
            busy.append(f"{n} test {stack.label} client(s)")
    return busy


def _probe(ctx: Context, state: State, service: str) -> str | None:
    """``None`` when ``service`` answers from the host, else why not."""
    stack = stack_service()
    _, container_port = _ports.services(stack)[service]
    port = state.ports[service]
    published = ctx.compose(state).published_port(service, container_port)
    if published is None:
        return "the port is not published"
    if published != port:
        return f"published on {published}, expected {port}"
    if service in ("db", "postgres_test"):
        return _services.pg_ready(ctx.postgres(state, test=service == "postgres_test"))
    return keyed_problem(ctx.keyed(state, test=service == stack.test_name))


def _ensure_reachable(ctx: Context, state: State, options: UpOptions) -> None:
    for service in _ports.services(stack_service()):
        problem = None
        for _ in range(20):  # the loopback forward can land after "healthy"
            problem = _probe(ctx, state, service)
            if problem is None:
                break
            time.sleep(0.25)
        if problem is None:
            continue
        port = state.ports[service]
        others = other_active(ctx, state)
        if (
            others
            and not options.force
            and not _confirm(
                ctx,
                f"{service} is healthy in Docker but not reachable at "
                f"{ctx.host}:{port} ({problem}); recreate it although "
                f"{len(others)} other checkout(s) use the services?",
            )
        ):
            raise DevError(
                f"{service} is healthy in Docker but not reachable at "
                f"{ctx.host}:{port} ({problem}); other checkouts use the services "
                f"({', '.join(others)}), so it was not recreated. `uv run sandloom "
                "dev up --force` recreates it"
            )
        ctx.say(
            f"{service} is not reachable at {ctx.host}:{port} ({problem}); "
            "recreating it"
        )
        ctx.compose(state).up([service], force_recreate=True)
        for _ in range(20):
            problem = _probe(ctx, state, service)
            if problem is None:
                break
            time.sleep(0.25)
        if problem is not None:
            raise DevError(
                f"{service} is still not reachable at {ctx.host}:{port} ({problem}) "
                "after recreating it. Restart Docker, then run "
                "`uv run sandloom dev up` again"
            )


def _finish_up(ctx: Context, state: State, options: UpOptions) -> int:
    changed = _apply_compose_file(ctx, state, options)
    write_state_env(ctx, state)
    save_state(ctx.state_dir, state)
    proc = ctx.compose(state).up()
    if proc.returncode != 0:
        detail = _docker.failure_reason(
            (proc.stderr or "") + "\n" + (proc.stdout or "")
        )
        raise DevError(
            "`docker compose up` failed"
            + (f": {detail}" if detail else "")
            + f" (project {state.project}; `uv run sandloom dev logs` shows the logs)"
        )
    if changed:
        ctx.say(f"applied {COMPOSE_FILE} to the services")
    _ensure_reachable(ctx, state, options)
    with ctx.checkout_lock(ctx.root):
        row = checkout_row(ctx, state)
        pg = ctx.postgres(state)
        created = _services.ensure_database(pg, row.database)
        if created:
            ctx.say(f"created the database {row.database}")
        notes = _context.write_checkout_files(ctx, state, row)
        _context.ensure_app_port(ctx, state)
        row.last_up = time.time()
        save_state(ctx.state_dir, state)
    for note in notes:
        ctx.say(note)
    migrate = created
    if not migrate:
        with contextlib.suppress(*ctx.errors()):
            migrate = not _services.has_tables(pg, row.database)
    ctx.needs_migrate = migrate
    _print_summary(ctx, state, row, migrate=migrate)
    return 0
