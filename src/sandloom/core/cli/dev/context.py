"""Shared context, URLs, selection, locks, app ports, and leftover handling."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from dotenv import dotenv_values

import sandloom.core.cli.ui as _ui
import sandloom.core.testing.workers as _workers
from sandloom.core.cli import stack_service as _stack
from sandloom.core.cli.dev import docker as _docker
from sandloom.core.cli.dev import envfile as _envfile
from sandloom.core.cli.dev import errors as _errors
from sandloom.core.cli.dev import ports as _ports
from sandloom.core.cli.dev import process as _process
from sandloom.core.cli.dev import services as _services
from sandloom.core.cli.dev.identity import Identity
from sandloom.core.cli.dev.identity import resolve as resolve_identity
from sandloom.core.cli.dev.locks import FileLock, pid_alive
from sandloom.core.cli.dev.state import (
    CheckoutRow,
    State,
    atomic_write,
    load_state,
    save_state,
)
from sandloom.core.cli.url_text import drop_urls
from sandloom.core.testing.machine import sandloom_home

#: A checkout that ran ``dev up`` this recently counts as using the servers.
ACTIVE_SECONDS = 24 * 3600
#: Test databases unused this long (and unlocked) are pruned.
STALE_TEST_DAYS = 3.0
STATE_COMPOSE = "docker-compose.dev.yml"
STATE_ENV = "dev.env"
RUN_FILE = Path("run") / "dev-run.json"
DEFAULT_APP_PORT = 8000
#: How long a sticky service port that looks taken is checked again before it
#: moves: Docker Desktop releases a published port a moment after ``down``.
PORT_SETTLE_SECONDS = 5.0
PORT_SETTLE_STEP = 0.25
#: A ``dev down`` this recent means our containers are just stopping: a port
#: Docker's own proxy still holds is ours, not a stranger's.
STOPPING_SECONDS = 120.0
#: Listeners that hold a published port for Docker (Docker Desktop, Colima,
#: OrbStack, Lima, the Linux ``docker-proxy``): command-name prefixes, and
#: ``ssh`` (Colima's and Lima's port forwards).
DOCKER_PORT_HOLDERS = (
    "com.docker.",
    "vpnkit",
    "docker-proxy",
    "orbstack",
    "limactl",
)


class DevError(RuntimeError):
    """A refusal or failure: printed as one ``error:`` line, exit 1."""


#: An external state from before ``--kv-url`` (``dev.json`` holds ``redis_url``
#: and no ``kv_url``): ``up``, ``status``, ``run``, ``reset`` and ``prune`` stop
#: on it and touch nothing, since the server it named is not known any more.
NO_KV_URL = (
    "the state of this repository names no key-value server "
    "(dev.json predates `--kv-url`): run `uv run sandloom dev up "
    "--services external --kv-url URL` again"
)


def stack_service() -> _stack.StackService:
    """The standard stack's keyed server (its driver package describes it), or
    a :class:`DevError` that says which package to install."""
    try:
        return _stack.load()
    except _stack.StackServiceError as exc:
        raise DevError(str(exc)) from exc


@dataclass
class Context:
    identity: Identity
    environ: Mapping[str, str]
    out: TextIO = field(default_factory=lambda: sys.stdout)
    err: TextIO = field(default_factory=lambda: sys.stderr)
    interactive: bool = False
    #: Show Docker Compose's own progress (``--verbose`` / ``--debug``).
    verbose: bool = False
    #: Set by ``up``: this checkout's database is new or holds no table.
    needs_migrate: bool = False
    #: What ``row_selection`` read in this command, by checkout path and
    #: composition root.
    selections: dict[tuple[str, str], CompositionSelection] = field(
        default_factory=dict
    )

    # --------------------------------------------------------------- paths
    @property
    def home(self) -> Path:
        return sandloom_home(self.environ)

    @property
    def state_dir(self) -> Path:
        """This machine's part of the repository state.

        Keyed by the machine id: a devcontainer or a sandboxed agent with its
        own HOME on the same repository keeps its own compose project, ports
        and checkout rows instead of replacing the other's."""
        return self.identity.state_dir / "machines" / self.identity.machine

    @property
    def root(self) -> Path:
        return self.identity.root

    @property
    def host(self) -> str:
        return _docker.docker_host(self.environ)

    @property
    def style(self) -> _ui.Style:
        """How ``out`` is written (colour only at a terminal; the plain text
        is the same either way)."""
        return _ui.style_for(self.out, self.environ)

    def say(self, text: str) -> None:
        print(text, file=self.out, flush=True)

    def warn(self, text: str) -> None:
        print(f"warning: {text}", file=self.err, flush=True)

    # --------------------------------------------------------------- locks
    def machine_lock(self) -> FileLock:
        return FileLock(
            self.home / "ports.lock",
            waiting="waiting for another sandloom dev command choosing ports",
            out=self.err,
        )

    def repo_lock(self, command: str = "sandloom dev") -> FileLock:
        repository = self.identity.repository
        where = repository.parent if repository.name == ".git" else repository
        return FileLock(
            self.state_dir / "dev.lock",
            command=command,
            waiting=f"waiting for another `{command}` in {where}",
            out=self.err,
        )

    def checkout_lock(self, root: Path) -> FileLock:
        return FileLock(root / ".sandloom" / "checkout.lock", out=self.err)

    # ------------------------------------------------------------- compose
    def compose(self, state: State) -> _docker.Compose:
        return _docker.Compose(
            project=state.project,
            compose_file=self.state_dir / STATE_COMPOSE,
            env_file=self.state_dir / STATE_ENV,
            environ=self.environ,
        )

    def postgres(self, state: State, *, test: bool = False) -> _services.Postgres:
        if state.is_external:  # one server holds the dev and the test databases
            return _services.Postgres.from_url(state.external["database_url"])
        if test:
            return _services.Postgres(
                self.host, state.ports["postgres_test"], *_services.TEST_CREDENTIALS
            )
        return _services.Postgres(
            self.host, state.ports["db"], *_services.DEV_CREDENTIALS
        )

    def keyed(self, state: State, *, test: bool = False) -> _stack.KeyedServer:
        """The stack's keyed server (the disposable test one when ``test``)."""
        stack = stack_service()
        if state.is_external:
            url = state.external.get("kv_url")
            if not url:
                raise DevError(NO_KV_URL)
            return stack.parse(url)
        return stack.server(
            self.host, state.ports[stack.test_name if test else stack.name]
        )

    def errors(self) -> tuple[type[BaseException], ...]:
        """What a client raises when a dev service is down or refuses us."""
        return _services.service_errors(stack_service().errors())


# --------------------------------------------------------------------------- #
# Shared helpers
# --------------------------------------------------------------------------- #


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def in_ci(environ: Mapping[str, str]) -> bool:
    return _truthy(environ.get("CI"))


def write_state_env(ctx: Context, state: State) -> None:
    lines = [
        "# Written by `sandloom dev up`: the compose project's ports.",
        f"SANDLOOM_DEV_PROJECT={state.project}",
        *(
            f"{var}={state.ports[service]}"
            for service, (var, _) in _ports.services(stack_service()).items()
            if service in state.ports
        ),
    ]
    atomic_write(ctx.state_dir / STATE_ENV, "\n".join(lines) + "\n")


#: Run in the checkout (its own directory first on ``sys.path``): reads the
#: ``DEFAULT_INFRA`` the composition root's package exports and prints it, with
#: the url option each selected driver declares, as one JSON line. A child
#: process, so that the app's package is the CHECKOUT's (never the one this
#: interpreter happens to import) and that nothing of it, not even its
#: settings, is imported into the CLI.
_READ_SELECTION = (
    "import json, os, sys\n"
    # ``python -c`` puts the cwd first on ``sys.path``, unless PYTHONSAFEPATH=1
    # drops it: the checkout's own package would not be found then.
    "sys.path.insert(0, os.getcwd())\n"
    "from sandloom.core.composition import root_default_infra\n"
    "from sandloom.core.infra.registry import declared_url_options\n"
    "infra = root_default_infra(sys.argv[1]) or {}\n"
    # The leading newline ends a line the app left open (a banner printed
    # without one), so the answer always starts its own line.
    "print('\\n' + sys.argv[2] + json.dumps({'infra': infra, "
    "'url_options': declared_url_options(infra)}))\n"
)

#: Prefix of the answer line: the app may print at import or at exit, so the
#: answer is the line that starts with it, never the last line of stdout.
_SELECTION_SENTINEL = "SANDLOOM-DEV-SELECTION:"


@dataclass(frozen=True, slots=True)
class CompositionSelection:
    """What the composition root selects: ``infra`` is its ``DEFAULT_INFRA`` and
    ``url_options`` the option holding the url of each selected driver that
    connects to a server (``{"<capability>.<driver>": option}``), as the drivers
    declare it."""

    infra: Mapping[str, Mapping[str, Mapping[str, object]]]
    url_options: Mapping[str, str]


def _composition_root(ctx: Context, env_text: str) -> str:
    """The module of the composition root: the environment, then ``.env``, else
    ``<app>.asgi``."""
    named, _ = _envfile.winning_assignment(env_text, "SANDLOOM_COMPOSITION_ROOT")
    root = ctx.environ.get("SANDLOOM_COMPOSITION_ROOT") or named
    return (root or f"{ctx.identity.app}.asgi").partition(":")[0].strip()


def composition_selection(
    ctx: Context,
    env_text: str,
    checkout: Path | None = None,
    *,
    command: str = "dev up",
) -> CompositionSelection:
    """The driver selection (``DEFAULT_INFRA``) of the app's composition root,
    read in ``checkout`` (default: the repository root) by a child process:
    which instances exist, so which ones get a url. Empty when the root
    has no package or exports none (a checkout of the framework itself). Any
    failure of the read, of any kind, stops the command naming the root."""
    name = _composition_root(ctx, env_text)
    refusal = (
        f"cannot read DEFAULT_INFRA of the composition root {name!r}: %s. "
        "Fix the import (or SANDLOOM_COMPOSITION_ROOT in .env), then run "
        f"`uv run sandloom {command}` again"
    )
    try:
        proc = _process.run(
            [sys.executable, "-c", _READ_SELECTION, name, _SELECTION_SENTINEL],
            env=ctx.environ,
            cwd=checkout or ctx.root,
            timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DevError(refusal % (str(exc) or type(exc).__name__)) from exc
    lines = [
        line.removeprefix(_SELECTION_SENTINEL)
        for line in proc.stdout.splitlines()
        if line.startswith(_SELECTION_SENTINEL)
    ]
    if proc.returncode != 0 or not lines:
        # The child's last stderr line can carry a url or a secret (a settings
        # error echoes its input): it is shown only when a debug switch is on,
        # and without any url, which can hold a password anywhere in it.
        what = f"it exited with code {proc.returncode}" + (
            "" if lines else " and printed no answer"
        )
        if ctx.verbose:
            tail = (proc.stderr.strip().splitlines() or ["it printed nothing"])[-1]
            what += f": {drop_urls(tail)}"
        else:
            what += (
                f" (`uv run sandloom --debug {command}` or `SANDLOOM_DEBUG=1`"
                " shows its last error line)"
            )
        raise DevError(refusal % what)
    try:
        answer = json.loads(lines[-1])
    except ValueError as exc:
        raise DevError(refusal % f"its answer is not JSON ({exc})") from exc
    if (
        not isinstance(answer, dict)
        or not isinstance(answer.get("infra"), dict)
        or not isinstance(answer.get("url_options"), dict)
    ):
        raise DevError(refusal % "its answer is not an object")
    return CompositionSelection(answer["infra"], answer["url_options"])


def _env_text(row: CheckoutRow) -> str:
    try:
        return (Path(row.path) / _envfile.ENV_FILE).read_text(encoding="utf-8")
    except OSError:
        return ""


def row_selection(ctx: Context, row: CheckoutRow) -> CompositionSelection:
    """The composition selection of ``row``'s checkout. It is read by a child
    process, once per command: ``dev up`` asks for it when it writes the files
    and again for its summary, and the second ask is the first answer (the
    checkout's code does not change between the two)."""
    env_text = _env_text(row)
    key = (row.path, _composition_root(ctx, env_text))
    if key not in ctx.selections:
        ctx.selections[key] = composition_selection(ctx, env_text, Path(row.path))
    return ctx.selections[key]


def checkout_urls(
    ctx: Context,
    state: State,
    row: CheckoutRow,
    selection: CompositionSelection | None = None,
) -> dict[str, str]:
    """``DATABASE_URL`` and, when the composition has instances on the keyed
    server, the managed ``INFRA`` (JSON): the cache instances on this checkout's
    cache index, every persistent one (security store, lease, event streams,
    task-queue broker) on its broker index, never on the cache's."""
    server = ctx.keyed(state)
    urls = {"DATABASE_URL": ctx.postgres(state).url(row.database)}
    env_text = _env_text(row)
    bus, _ = _envfile.winning_assignment(env_text, "EVENT_BUS_BACKEND")
    if selection is None:
        selection = row_selection(ctx, row)
    managed = _envfile.managed_infra(
        selection.infra,
        selection.url_options,
        cache_url=server.url(row.cache_index),
        persistent_url=server.url(row.broker_index),
        memory_bus=(ctx.environ.get("EVENT_BUS_BACKEND") or bus).strip().lower()
        == "memory",
    )
    if managed:
        urls["INFRA"] = json.dumps(managed, separators=(",", ":"))
    return urls


def _test_env_infra(row: CheckoutRow) -> str | None:
    """The ``INFRA`` of the checkout's ``.env.test`` (what the harness merges the
    test overrides into), ``None`` when that file states none.

    Read with ``dotenv_values``, as the harness does (``worker_env_values``): a
    trailing comment, a ``${VAR}`` and a multi-line value come out the same."""
    return dotenv_values(Path(row.path) / ".env.test").get("INFRA") or None


def _selects_url_instance(selection: CompositionSelection, capability: str) -> bool:
    """The composition's ``default`` instance of ``capability`` runs on a driver
    that connects by url."""
    spec = selection.infra.get(capability, {}).get("default")
    return (
        spec is not None
        and f"{capability}.{spec.get('driver')}" in selection.url_options
    )


def test_urls(
    ctx: Context,
    state: State,
    row: CheckoutRow,
    selection: CompositionSelection | None = None,
) -> dict[str, str]:
    """The test resources of ``row``: always the database; the cache and broker
    override names only where the composition has a ``default`` instance of that
    capability on a url driver, and where the ``INFRA`` of the checkout's
    ``.env.test`` (the one the harness merges them into) declares a url on that
    capability's ``default`` instance: the harness refuses an override with no
    instance to replace, so a checkout that wrote one could not run its tests.
    An empty selection (the framework's own checkout, no composition) is judged by
    ``.env.test`` alone. A ``.env.test`` with no ``INFRA`` takes none: the harness
    raises ``UnmatchedOverrideError`` on an override it has no instance for, so
    ``dev up`` writes none and the tests run on what ``.env.test`` names."""
    stack = stack_service()
    server = ctx.keyed(state, test=True)
    urls = {
        "SANDLOOM_TEST_DATABASE_URL": ctx.postgres(state, test=True).url(
            row.test_database
        )
    }
    if selection is None:
        selection = row_selection(ctx, row)
    indexes = {
        "CACHE_URL": stack.test_cache_index,
        "BROKER_URL": stack.test_broker_index,
    }
    takes = _workers.overrides_infra_can_take(_test_env_infra(row))
    for name, capability in _workers.INFRA_URL_CAPABILITIES.items():
        wanted = not selection.infra or _selects_url_instance(selection, capability)
        if wanted and name in takes:
            urls[f"{_workers.OVERRIDE_PREFIX}{name}"] = server.url(indexes[name])
    return urls


def keyed_problem(server: _stack.KeyedServer) -> str | None:
    """``None`` when ``server`` answers, else why not."""
    return stack_service().problem(server)


def allocate_indexes(state: State, path: str, *, main: bool) -> tuple[int, int]:
    """The dev index pair of a new checkout: (1, 2) for the main checkout when
    free, else the lowest free pair (index 0 stays unused)."""
    used = state.used_indexes(besides=path)
    if main and not {1, 2} & used:
        return (1, 2)
    count = stack_service().index_count
    free = [i for i in range(1, count) if i not in used]
    if len(free) < 2:
        raise DevError(
            f"the dev {stack_service().label} has no free database index left ({count})"
        )
    return (free[0], free[1])


def _external_indexes(ctx: Context, state: State, path: str) -> tuple[int, int]:
    """The pair for a new checkout on the person's own keyed server: two indexes
    no other checkout uses that hold no key there (their data may live in any
    index; ``reset`` and ``prune`` flush ours), (1, 2) first for the main one."""
    stack = stack_service()
    used = state.used_indexes(besides=path)
    first = [1, 2] if ctx.identity.main and not {1, 2} & used else []
    candidates = first + [
        i for i in range(1, stack.index_count) if i not in used and i not in first
    ]
    server = ctx.keyed(state)
    found = stack.empty_indexes(server, candidates)
    if len(found) < 2:
        raise DevError(
            f"your {stack.label} at {server.address} has no two empty database "
            "indexes for this checkout (dev reset and prune flush them). Free two, "
            "raise `databases` in its config, or use --services docker"
        )
    return (found[0], found[1])


def checkout_row(ctx: Context, state: State) -> CheckoutRow:
    key = str(ctx.root)
    row = state.checkouts.get(key)
    if row is None:
        if state.is_external:
            cache, broker = _external_indexes(ctx, state, key)
        else:
            cache, broker = allocate_indexes(state, key, main=ctx.identity.main)
        row = CheckoutRow(
            path=key,
            database=ctx.identity.database,
            cache_index=cache,
            broker_index=broker,
            test_database=ctx.identity.test_database,
        )
        state.checkouts[key] = row
    return row


def write_checkout_files(ctx: Context, state: State, row: CheckoutRow) -> list[str]:
    """``.env`` block and ``.env.test.local`` of ``row`` (call under its lock)."""
    root = Path(row.path)
    notes = []
    if _envfile.seed_env(root):
        notes.append(f"created {root / '.env'} from .env.example (fresh JWT_SECRET)")
    selection = row_selection(ctx, row)
    try:
        wrote = _envfile.write_env_block(
            root / ".env", checkout_urls(ctx, state, row, selection)
        )
    except _envfile.InvalidInfra as exc:
        raise DevError(
            f"{root / '.env'}: {exc}. `dev up` merges your INFRA into its block "
            "and does not guess: fix that line, then run it again"
        ) from exc
    if wrote:
        notes.append(f"wrote the sandloom dev block of {root / '.env'}")
    urls = test_urls(ctx, state, row, selection)
    if _envfile.write_test_local(root, urls, stack_service().label):
        notes.append(f"wrote {root / '.env.test.local'}")
    if ctx.environ.get("INFRA") and _test_env_infra(row) is None:
        # The test run takes the shell's INFRA only where .env.test declares
        # none (an INFRA in .env.test replaces the shell's); dev up reads
        # .env.test only, so it cannot tell which instances the shell's has.
        notes.append(
            "INFRA is exported in your shell and .env.test states none: dev up "
            "wrote no SANDLOOM_TEST_CACHE_URL / SANDLOOM_TEST_BROKER_URL, so the "
            "tests run on the servers that INFRA names (declare INFRA in "
            ".env.test, or unset it)"
        )
    return notes


def other_active(ctx: Context, state: State, *, now: float | None = None) -> list[str]:
    """Other checkouts that ran ``dev up`` in the last 24 h (and still exist)."""
    now = time.time() if now is None else now
    return sorted(
        path
        for path, row in state.checkouts.items()
        if path != str(ctx.root)
        and Path(path).exists()
        and now - row.last_up < ACTIVE_SECONDS
    )


def run_file(root: Path) -> Path:
    return root / ".sandloom" / RUN_FILE


def live_run(root: Path) -> dict[str, Any] | None:
    """The live ``dev run`` of the checkout at ``root`` (its pid file). The
    marker also records when that process started (``pid_started``, as ``ps``
    says): a pid that runs with another start time is another process (the
    system reused it, after a reboot say), so no run is live."""
    try:
        data = json.loads(run_file(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("host") not in (None, socket.gethostname()):
        return None
    try:
        pid = int(data.get("pid") or 0)
    except (TypeError, ValueError):
        return None
    if not pid_alive(pid):
        return None
    recorded = data.get("pid_started")
    if isinstance(recorded, int | float) and not isinstance(recorded, bool):
        actual = _process.started_at(pid, _errors.environment())
        # ``ps`` that cannot say leaves the pid trusted, as before the record.
        if (
            actual is not None
            and abs(actual - recorded) > _process.START_TOLERANCE_SECONDS
        ):
            return None
    return data


#: How long :func:`stop_leftovers` lets a leftover exit after SIGTERM, then kills it.
LEFTOVER_STOP_SECONDS = 10.0

#: How long :func:`stop_leftovers` waits for a killed leftover to be gone.
LEFTOVER_KILL_SECONDS = 2.0


def _record_children(marker: Path, children: Mapping[str, tuple[int, float]]) -> None:
    """Put the pid and start time of each process this ``dev run`` started
    (``{name: (pid, started)}``: the app server, the worker, the beat) into its
    run marker, for :func:`stop_leftovers` of a run that is killed."""
    with contextlib.suppress(OSError, ValueError):
        data = json.loads(marker.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("pid") == os.getpid():
            data["children"] = {
                name: {"pid": pid, "started": started}
                for name, (pid, started) in children.items()
            }
            atomic_write(marker, json.dumps(data) + "\n")


def _recorded_children(root: Path) -> dict[str, tuple[int, float]]:
    """The processes the run marker of ``root`` records (``{name: (pid,
    started)}``): none when it records none, is unreadable, or is another
    host's."""
    try:
        data = json.loads(run_file(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("host") not in (
        None,
        socket.gethostname(),
    ):
        return {}
    recorded = data.get("children")
    found: dict[str, tuple[int, float]] = {}
    for name, entry in (recorded if isinstance(recorded, dict) else {}).items():
        pid = entry.get("pid") if isinstance(entry, dict) else None
        started = entry.get("started") if isinstance(entry, dict) else None
        if (
            isinstance(pid, int)
            and not isinstance(pid, bool)
            and isinstance(started, int | float)
        ):
            found[str(name)] = (pid, float(started))
    return found


def _live_recorded(ctx: Context) -> tuple[dict[str, int], list[str]]:
    """``(leftovers, unverified)`` of the run marker: the recorded processes
    that still run and started when recorded (``{name: pid}``), and those that
    run but whose start time ``ps`` cannot give. A pid that runs with another
    start time is another process, in neither."""
    leftovers: dict[str, int] = {}
    unverified: list[str] = []
    for name, (pid, started) in _recorded_children(ctx.root).items():
        if not pid_alive(pid):
            continue
        actual = _process.started_at(pid, ctx.environ)
        if actual is None:
            unverified.append(f"{name} (pid {pid})")
        elif abs(actual - started) <= _process.START_TOLERANCE_SECONDS:
            leftovers[name] = pid
    return leftovers, unverified


def stop_leftovers(ctx: Context) -> None:
    """Stop what a ``dev run`` of this checkout left running when it was killed
    (SIGKILL, a crash: no ``finally`` ran). Its worker would keep consuming
    with the old code, its beat would hold the lease so that the next beat only
    stands by, and its app server would hold the port.

    The run marker names those processes. One is stopped only when it is still
    the process that was started: ``ps`` says it started when the marker
    recorded, so a pid the system handed to another process since is left
    alone. One line says what was stopped; a process whose start time ``ps``
    cannot give is left alone and named."""
    leftovers, unverified = _live_recorded(ctx)
    if unverified:
        ctx.warn(
            f"{', '.join(unverified)} of a previous dev run may still be running: "
            "`ps` could not say when it started, so it was left alone"
        )
    if not leftovers:
        return
    for pid in leftovers.values():
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + LEFTOVER_STOP_SECONDS
    while time.monotonic() < deadline and any(pid_alive(p) for p in leftovers.values()):
        time.sleep(0.1)
    # SIGKILL only a process that is still the one recorded: one that exited
    # during the wait may have handed its pid to another process.
    recorded = _recorded_children(ctx.root)
    killed: list[int] = []
    stopped: list[str] = []
    for name, pid in leftovers.items():
        if not pid_alive(pid):
            stopped.append(f"{name} (pid {pid})")
            continue
        actual = _process.started_at(pid, ctx.environ)
        if (
            actual is None
            or abs(actual - recorded[name][1]) > _process.START_TOLERANCE_SECONDS
        ):
            ctx.warn(
                f"{name} (pid {pid}) of a previous dev run ignored the stop, and "
                "is no longer the process that was recorded (or `ps` cannot say "
                "when it started): it was left alone"
            )
            continue
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGKILL)
        killed.append(pid)
        stopped.append(f"{name} (pid {pid})")
    # Bounded: a process in uninterruptible sleep outlasts SIGKILL for a while,
    # and the port check that follows must not wait for it.
    end = time.monotonic() + LEFTOVER_KILL_SECONDS
    while time.monotonic() < end and any(pid_alive(p) for p in killed):
        time.sleep(0.05)
    if stopped:
        ctx.warn(
            "a previous dev run did not shut down; stopped what it left running: "
            + ", ".join(stopped)
        )


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _confirm(ctx: Context, question: str) -> bool:
    if not ctx.interactive:
        return False
    try:
        answer = input(f"{question} [y/N] ")
    except EOFError:
        return False
    return answer.strip().lower() in {"y", "yes"}


@dataclass
class UpOptions:
    recreate: bool = False
    force: bool = False
    adopt: bool = False
    pull: bool = True
    #: ``docker`` / ``external`` switches the mode (kept in the state);
    #: ``None`` keeps the stored one.
    services: str | None = None
    database_url: str | None = None
    kv_url: str | None = None


@contextlib.contextmanager
def _checkout_locks(ctx: Context, paths: list[str]) -> Iterator[None]:
    with contextlib.ExitStack() as stack:
        for path in sorted(paths):
            if Path(path).is_dir():
                stack.enter_context(ctx.checkout_lock(Path(path)))
        yield


def stored_external(ctx: Context) -> bool:
    """This repository's services are the person's own (``--services
    external``)."""
    state = load_state(ctx.state_dir)
    return state is not None and state.is_external


def _infra_lines(urls: Mapping[str, str]) -> list[str]:
    """One line per instance of the managed ``INFRA`` of ``urls``."""
    managed = json.loads(urls.get("INFRA") or "{}")
    return [
        f"           INFRA {capability}.{name} {option}={value}"
        for capability, instances in managed.items()
        for name, spec in instances.items()
        for option, value in spec.items()
    ]


def _print_summary(
    ctx: Context, state: State, row: CheckoutRow, *, migrate: bool
) -> None:
    """The URLs, then the next command: the migrations only for a database
    that was just created or holds no table yet."""
    selection = row_selection(ctx, row)
    urls = checkout_urls(ctx, state, row, selection)
    tests = test_urls(ctx, state, row, selection)
    gui = ctx.postgres(state).url(row.database, driver="postgresql")
    port = state.app_ports.get(row.path)
    serve = "uv run sandloom dev run" + (f" (http://127.0.0.1:{port})" if port else "")
    following = (
        f"next: uv run sandloom migrate upgrade-all --apply, then {serve}"
        if migrate
        else f"next: {serve}"
    )
    if state.is_external:
        heading = (
            f"using your own PostgreSQL at {ctx.postgres(state).address} and "
            f"{stack_service().label} at {ctx.keyed(state).address}"
        )
    else:
        heading = f"dev services up (compose project {state.project})"
    ctx.say(
        "\n".join(
            [
                ctx.style.green(heading),
                f"  app      DATABASE_URL={urls['DATABASE_URL']}",
                *_infra_lines(urls),
                "  tests    SANDLOOM_TEST_DATABASE_URL="
                + tests["SANDLOOM_TEST_DATABASE_URL"],
                f"  GUI      {gui}",
                following,
            ]
        )
    )


def port_listener(port: int) -> tuple[str, int] | None:
    """The command name and pid listening on ``port`` (``lsof``), when the
    tool exists and tells."""
    if _process.which("lsof") is None:
        return None
    try:
        proc = _process.run(
            ["lsof", "+c", "0", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"],
            env=_errors.environment(),
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    rows = proc.stdout.strip().splitlines()[1:]
    if not rows:
        return None
    parts = rows[0].split()
    if len(parts) < 2 or not parts[1].isdigit():
        return None
    # lsof escapes a space in the command name (`OrbStack\x20Helper`).
    return parts[0].replace("\\x20", " "), int(parts[1])


def port_holder(port: int) -> str | None:
    """Who listens on ``port``, for a message (``lsof``)."""
    found = port_listener(port)
    return f"{found[0]} (pid {found[1]})" if found else None


def free_port(
    preferred: int = DEFAULT_APP_PORT + 1,
    *,
    skip: Collection[int] = (),
    is_free: Callable[[int], bool] | None = None,
) -> int:
    check = _ports.port_free if is_free is None else is_free
    for port in range(preferred, preferred + 200):
        if port not in skip and check(port):
            return port
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def app_target(root: Path, app: str, environ: Mapping[str, str]) -> str:
    composition = (environ.get("SANDLOOM_COMPOSITION_ROOT") or "").strip()
    if not composition:
        values = dotenv_values(root / ".env") if (root / ".env").is_file() else {}
        composition = (values.get("SANDLOOM_COMPOSITION_ROOT") or "").strip()
    composition = composition or f"{app}.asgi"
    return composition if ":" in composition else f"{composition}:app"


def ensure_app_port(
    ctx: Context, state: State, *, is_free: Callable[[int], bool] | None = None
) -> int:
    """This checkout's app port, chosen once and kept in the state: 8000
    when free, else the next free one; never another checkout's. The
    caller holds the repository lock and saves the state."""
    key = str(ctx.root)
    port = state.app_ports.get(key)
    if port:
        return port
    siblings = {p for k, p in state.app_ports.items() if k != key}
    taken = siblings | set(state.ports.values())
    check = _ports.port_free if is_free is None else is_free
    port = free_port(DEFAULT_APP_PORT, skip=taken, is_free=check)
    if not check(port):  # nothing free near 8000: keep 8000, dev run says why
        port = DEFAULT_APP_PORT
    state.app_ports[key] = port
    return port


def app_url(root: Path, environ: Mapping[str, str]) -> str | None:
    """Where this checkout's app answers: its live ``dev run`` (the run
    file), else its sticky app port (``dev up``); ``None`` when neither is
    known. ``sandloom admin create`` / ``invite`` build their links on it."""
    live = live_run(root)
    if live is not None:
        url = live.get("url")
        if isinstance(url, str) and url.startswith("http"):
            return url.rstrip("/")
        port = live.get("port")
        if isinstance(port, int) and 0 < port < 65536:
            return f"http://127.0.0.1:{port}"
    try:
        ctx = Context(identity=resolve_identity(root, environ), environ=environ)
    except (OSError, ValueError):
        return None
    state = load_state(ctx.state_dir)
    port = state.app_ports.get(str(ctx.root)) if state is not None else None
    return f"http://127.0.0.1:{port}" if port else None


def _sticky_app_port(ctx: Context) -> int | None:
    """This checkout's app port; chosen now (and saved) for a state from
    before app ports, ``None`` without a state."""
    with ctx.repo_lock("sandloom dev run"):
        state = load_state(ctx.state_dir)
        if state is None:
            return None
        known = state.app_ports.get(str(ctx.root))
        if known or str(ctx.root) not in state.checkouts:
            return known
        port = ensure_app_port(ctx, state)
        save_state(ctx.state_dir, state)
        return port


def app_port(port: str | None, *, sticky: int | None = None) -> int:
    """The port ``dev run`` serves on: ``port``, else the checkout's sticky
    one, else 8000 (``DevError`` naming the holder when it is taken)."""
    if port == "auto":
        return free_port(DEFAULT_APP_PORT)
    if port in (None, ""):
        number = sticky or DEFAULT_APP_PORT
    else:
        try:
            number = int(str(port))
        except ValueError as exc:
            raise DevError(f"--port takes a number or `auto`, not {port!r}") from exc
    if _ports.port_free(number):
        return number
    holder = port_holder(number)
    suggestion = free_port(number + 1)
    raise DevError(
        f"port {number} is in use"
        + (f" by {holder}" if holder else "")
        + f"; port {suggestion} is free: uv run sandloom dev run --port "
        f"{suggestion} (or --port auto)"
    )


def _own_database_url(root: Path) -> str:
    """The checkout's own database (``""``: none): the ``DATABASE_URL`` that
    wins in ``.env`` (the last assignment) when it is outside the managed
    block and its database takes its schema from the models (SQLite). ``dev
    run`` serves it as it is and ``dev up`` starts nothing for it; a
    PostgreSQL URL there stays ``dev up``'s to manage, as before."""
    try:
        text = (root / ".env").read_text(encoding="utf-8")
    except OSError:
        return ""
    url, outside = _envfile.winning_assignment(text, "DATABASE_URL")
    return url if outside and _schema_from_models(url) else ""


def _schema_from_models(url: str) -> bool:
    """Whether ``url``'s database takes its schema from the models (its
    renderer's ``schema_from_models`` fact: SQLite)."""
    scheme, sep, _ = url.partition("://")
    if not sep:
        return False
    # `sandloom dev` starts without SQLAlchemy (0.3 s and the settings): the
    # renderers load only when a .env names a database outside the block.
    from sandloom.core.sql_alchemy.portable import schema_from_models  # noqa: PLC0415 - cold: dev command - SQL renderers and settings load only when a .env names its own database

    return schema_from_models(scheme.split("+", 1)[0])


def _read_block(root: Path) -> dict[str, str]:
    try:
        return _envfile.read_block((root / ".env").read_text(encoding="utf-8"))
    except OSError:
        return {}
