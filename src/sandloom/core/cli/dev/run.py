"""``sandloom dev run``: uvicorn, background worker/beat planning, and shutdown."""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO

from dotenv import dotenv_values

import sandloom.core.cli.ui as _ui
from sandloom.core.cli.dev import context as _context
from sandloom.core.cli.dev import envfile as _envfile
from sandloom.core.cli.dev import ports as _ports
from sandloom.core.cli.dev import process as _process
from sandloom.core.cli.dev import services as _services
from sandloom.core.cli.dev import up as _up
from sandloom.core.cli.dev.context import (
    Context,
    DevError,
    UpOptions,
    _own_database_url,
    _read_block,
    _record_children,
    _sticky_app_port,
    app_target,
    in_ci,
    keyed_problem,
    live_run,
    run_file,
    stack_service,
    stored_external,
)
from sandloom.core.cli.dev.state import atomic_write, load_state
from sandloom.core.cli.inspection.model import INDEX as INSPECTION_INDEX
from sandloom.core.cli.inspection.read import parse_index as parse_inspection_index
from sandloom.core.url_split import split_url


def services_reachable(ctx: Context) -> bool:
    """Whether this checkout's dev PostgreSQL and keyed server answer from the
    host (``False`` without a state: no ``dev up`` yet)."""
    state = load_state(ctx.state_dir)
    if state is None:
        return False
    if not state.is_external and len(state.ports) < len(
        _ports.services(stack_service())
    ):
        return False
    if state.checkouts.get(str(ctx.root)) is None:
        return False
    return (
        _services.pg_ready(ctx.postgres(state)) is None
        and keyed_problem(ctx.keyed(state)) is None
    )


def _start_services(ctx: Context) -> None:
    """``dev run`` on stopped (or never started) services: ``dev up`` with
    its locks and checks, in one line; its failure is its own one line.
    Your own servers (external) are only checked: nothing is started."""
    if not stored_external(ctx):
        ctx.say("starting the dev services…")
    quiet = Context(
        identity=ctx.identity,
        environ=ctx.environ,
        out=io.StringIO(),
        err=ctx.err,
        interactive=ctx.interactive,
        verbose=ctx.verbose,
    )
    _up.up(quiet, UpOptions())
    if quiet.needs_migrate:
        ctx.warn(
            "the database has no tables yet: uv run sandloom migrate upgrade-all "
            "--apply"
        )


def run(
    ctx: Context, *, port: str | None, reload: bool, background: bool = True
) -> int:
    """Serve this checkout's app. The person's "run my app": stopped dev
    services are started first (unlike every other command), so the app
    never boots without its database. Not in CI, and not for a checkout
    that points ``DATABASE_URL`` at its own server instead of ``dev up``:
    exported, or set in ``.env`` outside the managed block (a SQLite file,
    say: ``DATABASE_URL=sqlite+aiosqlite:///./data/app.db``).

    A composition with a required periodic job (:func:`background_modules`)
    also gets a worker and a beat, started beside the app server with the same
    environment and stopped with it; ``background=False`` (``--no-background``)
    serves the app alone and prints the hint instead. What a run that was
    killed left behind (:func:`stop_leftovers`) is stopped first."""
    block = _read_block(ctx.root)
    own_database = _own_database_url(ctx.root)
    own_services = not own_database and (
        bool(block) or not ctx.environ.get("DATABASE_URL")
    )
    if (
        own_services
        and not in_ci(ctx.environ)
        and not live_run(ctx.root)
        and (not block or not services_reachable(ctx))
    ):
        _start_services(ctx)
        block = _read_block(ctx.root)
    if not block and not ctx.environ.get("DATABASE_URL") and not own_database:
        raise DevError(
            "this checkout has no dev services yet (the sandloom dev block of .env "
            "is empty): run `uv run sandloom dev up` first"
        )
    marker = run_file(ctx.root)
    existing = live_run(ctx.root)
    if existing:
        ctx.say(f"already running at {existing.get('url')} (pid {existing.get('pid')})")
        return 0
    sticky = _sticky_app_port(ctx) if port in (None, "") else None
    with ctx.checkout_lock(ctx.root):
        existing = live_run(ctx.root)
        if existing:
            ctx.say(
                f"already running at {existing.get('url')} (pid {existing.get('pid')})"
            )
            return 0
        # The marker of a run that was killed names what it left behind: stop
        # that before the port is chosen (its app server may hold it).
        _context.stop_leftovers(ctx)
        number = _context.app_port(port, sticky=sticky)
        url = f"http://127.0.0.1:{number}"
        record: dict[str, Any] = {
            "pid": os.getpid(),
            "host": socket.gethostname(),
            "port": number,
            "url": url,
            "started": time.time(),
        }
        pid_started = _process.started_at(os.getpid(), ctx.environ)
        if pid_started is not None:
            record["pid_started"] = pid_started
        atomic_write(marker, json.dumps(record) + "\n")
    env = dict(ctx.environ)
    if not own_database:
        # The checkout's services, explicitly: an exported URL would beat .env.
        for key in _envfile.exported_drift(block, env):
            ctx.warn(
                f"{key} is exported in this shell; dev run uses this checkout's block"
            )
        env.update(block)
    # A database built from the models (SQLite) whose tables lag them is set
    # aside and built fresh under `dev run` only, never by an app started
    # otherwise (SANDLOOM-B028). An explicit setting wins.
    env.setdefault(RECREATE_ON_MODEL_CHANGE_ENV, "true")
    argv = [
        sys.executable,
        "-m",
        "uvicorn",
        app_target(ctx.root, ctx.identity.app, ctx.environ),
        "--host",
        "127.0.0.1",
        "--port",
        str(number),
        *(["--reload"] if reload else []),
    ]
    ctx.say(f"sandloom dev run: {ctx.style.accent(url)} (health: {url}/health)")
    try:
        processes, overrides, announce = _background_plan(
            ctx, env, background=background, reload=reload
        )
        return _serve(
            ctx,
            argv,
            env,
            url=url,
            background=processes,
            additions=overrides,
            marker=marker,
            announce=announce,
        )
    finally:
        with contextlib.suppress(OSError, ValueError):
            data = json.loads(marker.read_text(encoding="utf-8"))
            if data.get("pid") == os.getpid():
                marker.unlink()


def _periodic_edges(root: Path) -> list[dict[str, Any]]:
    """The requirement edges of the composition record that need a worker and a
    beat: a ``taskqueue`` need with the ``periodic`` feature, ``required``. An
    absent or unreadable record has none."""
    try:
        doc = parse_inspection_index((root / INSPECTION_INDEX).read_text("utf-8"))
    except (OSError, ValueError):
        return []
    edges = doc.get("edges")
    if not isinstance(edges, list):
        return []
    return [
        edge
        for edge in edges
        if isinstance(edge, dict)
        and edge.get("kind") == "requires_capability"
        and edge.get("capability") == "taskqueue"
        and edge.get("required") is True
        and isinstance(edge.get("features"), list)
        and "periodic" in edge["features"]
        and isinstance(edge.get("owner"), str)
    ]


def background_modules(root: Path) -> list[str]:
    """The modules of the checkout's composition that require periodic jobs,
    read from the composition record ``sandloom generate`` keeps in
    ``.sandloom/inspection.json``. These jobs need a worker and a beat:
    ``dev run`` starts them beside the app server. An absent or unreadable
    record names none, so none is started: ``generate`` is where it is
    repaired."""
    return sorted(
        {edge["owner"].removeprefix("module:") for edge in _periodic_edges(root)}
    )


def background_instances(root: Path) -> list[str]:
    """The task queue instances those requirements name (sorted, each once): the
    worker and the beat run one of them."""
    return sorted(
        {
            edge["instance"]
            for edge in _periodic_edges(root)
            if isinstance(edge.get("instance"), str) and edge["instance"]
        }
    )


def background_note(modules: list[str]) -> str:
    """The one line ``dev run --no-background`` prints for ``modules`` (see
    :func:`background_modules`)."""
    return (
        f"background jobs of {', '.join(modules)} wait for a worker and a beat: "
        "run `uv run sandloom worker` and `uv run sandloom beat` in two other "
        "terminals"
    )


def background_started_note(
    modules: list[str], *, reload: bool, names: Sequence[str] = ("worker", "beat")
) -> str:
    """The one line ``dev run`` prints once it has started the worker and the
    beat (``names``: those that did start) for ``modules``. A reload restarts
    the app server only, which it says."""
    return (
        f"{' and '.join(names)} started for {', '.join(modules)} (stop with Ctrl-C; "
        "--no-background to skip"
        + ("; a code change reloads the web process only)" if reload else ")")
    )


#: The ``sandloom`` entry point of the interpreter that runs ``dev run``: the
#: package has no ``__main__`` for ``python -m sandloom``, and the console
#: script may not be on ``PATH`` (``uv run`` puts it there, a bare venv does not).
_SANDLOOM_ENTRY = "import sandloom; sandloom.main()"

#: The beat's state file, beside the run marker: ``.sandloom/run/`` is ignored by
#: git in every scaffold, so no schedule file lands in the repository.
BEAT_SCHEDULE = "celerybeat-schedule"


def background_argv(root: Path) -> dict[str, list[str]]:
    """The argv of each background process ``dev run`` starts for the checkout
    at ``root``, by name: ``sandloom worker`` and ``sandloom beat``."""
    entry = [sys.executable, "-c", _SANDLOOM_ENTRY]
    schedule = run_file(root).parent / BEAT_SCHEDULE
    return {
        "worker": [*entry, "worker"],
        "beat": [*entry, "beat", "--schedule", str(schedule)],
    }


#: The pool ``dev run`` gives its worker where the default one cannot start
#: (the ``worker_pool`` option of the ``celery`` task queue: one message at a
#: time, in the worker process itself).
WORKER_POOL = "solo"

#: The variable that names the task queue instance a worker runs. It is
#: ``sandloom.core.worker.TASKQUEUE_INSTANCE_ENV`` (a test keeps the two equal):
#: that module loads the settings and the infra registry, which no other
#: ``sandloom dev`` command needs.
WORKER_INSTANCE_ENV = "SANDLOOM_WORKER_TASKQUEUE"

WORKER_POOL_NOTE = (
    f"the worker runs the {WORKER_POOL} pool here (a prefork worker cannot start "
    "on macOS); set worker_pool in INFRA to choose another"
)


def _prefork_unavailable() -> bool:
    """Whether the task queue's default pool (``prefork``) cannot start here:
    on macOS its children are spawned, not forked, and a spawned child never
    sees the task table, so the worker refuses to start."""
    return sys.platform == "darwin"


def _infra_in_force(ctx: Context, env: Mapping[str, str]) -> _envfile.InfraMap | None:
    """The ``INFRA`` a process started with ``env`` in this checkout reads: the
    environment's, else the last assignment of ``.env`` (the order settings read
    them in). ``{}`` without one; ``None`` when it is not an INFRA object, which
    the process refuses itself, saying why."""
    raw = env.get(_envfile.INFRA)
    if raw is None:
        # Read as the worker reads it (python-dotenv): a trailing comment, an
        # `export` prefix and the quoting are the file format's, not ours.
        path = ctx.root / _envfile.ENV_FILE
        raw = (dotenv_values(path).get(_envfile.INFRA) if path.is_file() else "") or ""
    if not raw.strip():
        return {}
    try:
        return _envfile.infra_object(raw, "INFRA")
    except _envfile.InvalidInfra:
        return None


def background_env(ctx: Context, env: Mapping[str, str]) -> dict[str, dict[str, str]]:
    """What ``dev run`` adds to the environment of one background process, by
    name (``env`` is the app server's), for that child alone; the app server and
    a production worker are untouched.

    * The task queue instance: where ``SANDLOOM_WORKER_TASKQUEUE`` is unset and
      the periodic requirements name one instance (not ``default``), the worker
      and the beat get it, or they would look for ``default``. Several
      instances: a warning, and ``default`` as before.
    * Where ``prefork`` cannot start, the worker gets the :data:`WORKER_POOL`
      pool through ``INFRA``. Nothing of that is added when the task queue
      instance the worker runs already sets ``worker_pool`` or names a driver
      other than ``celery`` (in ``INFRA`` or in the composition's
      ``DEFAULT_INFRA`` under it), or when ``INFRA`` is not readable."""
    added: dict[str, dict[str, str]] = {}
    instance = env.get(WORKER_INSTANCE_ENV)
    if not instance:
        named = background_instances(ctx.root)
        if len(named) > 1:
            ctx.warn(
                f"the periodic jobs name several task queue instances "
                f"({', '.join(named)}): the worker and the beat run `default`; "
                f"set {WORKER_INSTANCE_ENV} to choose"
            )
        elif named and named[0] != "default":
            instance = named[0]
            added = {
                "worker": {WORKER_INSTANCE_ENV: instance},
                "beat": {WORKER_INSTANCE_ENV: instance},
            }
    pool = _solo_infra(ctx, env, instance or "default")
    if pool is not None:
        added.setdefault("worker", {})[_envfile.INFRA] = pool
    return added


def _solo_infra(ctx: Context, env: Mapping[str, str], instance: str) -> str | None:
    """The ``INFRA`` (as JSON) that gives the worker of task queue ``instance``
    the solo pool, or ``None`` when it needs none (see :func:`background_env`)."""
    if not _prefork_unavailable():
        return None
    infra = _infra_in_force(ctx, env)
    if infra is None:
        return None
    spec = infra.get("taskqueue", {}).get(instance, {})
    if "worker_pool" in spec or spec.get("driver", "celery") != "celery":
        return None
    # The composition's own selection is under INFRA: its worker_pool or its
    # driver counts too. Read (a child process) only when INFRA settled nothing.
    selected = (
        _context.composition_selection(
            ctx, _env_text_of(ctx.root), ctx.root, command="dev run"
        )
        .infra.get("taskqueue", {})
        .get(instance, {})
    )
    if spec.get("driver", selected.get("driver")) != selected.get("driver"):
        selected = {}  # another driver starts empty: its options are not ours
    effective = {**selected, **spec}
    if "worker_pool" in effective or effective.get("driver", "celery") != "celery":
        return None
    pool: _envfile.InfraMap = {"taskqueue": {instance: {"worker_pool": WORKER_POOL}}}
    return json.dumps(_envfile.merge_infra(infra, pool), separators=(",", ":"))


def _env_text_of(root: Path) -> str:
    try:
        return (root / _envfile.ENV_FILE).read_text(encoding="utf-8")
    except OSError:
        return ""


def _background_plan(
    ctx: Context, env: Mapping[str, str], *, background: bool, reload: bool
) -> tuple[
    dict[str, list[str]],
    dict[str, dict[str, str]],
    Callable[[Sequence[str]], None] | None,
]:
    """``(argv, environment additions, announce)`` of the processes ``dev run``
    starts beside the app server, each by name: none (and the hint said now)
    with ``background`` off, none when no module needs a worker and a beat.
    ``announce`` says what was started, with the names of the processes that
    did start: it is called once they have, not before."""
    needing = background_modules(ctx.root)
    if not needing:
        return {}, {}, None
    if not background:
        ctx.say(background_note(needing))
        return {}, {}, None
    overrides = background_env(ctx, env)

    def announce(names: Sequence[str]) -> None:
        if not names:
            return
        ctx.say(background_started_note(needing, reload=reload, names=names))
        if _envfile.INFRA in overrides.get("worker", {}) and "worker" in names:
            ctx.say(WORKER_POOL_NOTE)

    return background_argv(ctx.root), overrides, announce


#: The setting ``dev run`` turns on for the app it serves
#: (``DB_RECREATE_ON_MODEL_CHANGE``, SANDLOOM-B028).
RECREATE_ON_MODEL_CHANGE_ENV = "DB_RECREATE_ON_MODEL_CHANGE"


#: How long ``dev run`` waits for the app to answer before it gives up on
#: the banner (the server keeps running either way).
BANNER_TIMEOUT = 300.0


def _answers(url: str, timeout: float = 2.0) -> int | None:
    """The HTTP status of ``GET url``, an ``http://`` URL ``dev run`` built
    (``None``: no answer). No redirect is followed: one counts as served."""
    parts = split_url(url)
    connection = http.client.HTTPConnection(
        parts.hostname or "127.0.0.1", parts.port or 80, timeout=timeout
    )
    try:
        connection.request("GET", parts.path or "/")
        return int(connection.getresponse().status)
    except (OSError, http.client.HTTPException):
        return None
    finally:
        connection.close()


def banner(style: _ui.Style, app: str, url: str, *, console: bool, docs: bool) -> str:
    """What is running, once the app answers: the app, the console (when
    served), the API docs (when enabled) and the health check."""
    rows = [("App", style.accent(f"{url}/"))]
    if console:
        rows.append(("Admin console", style.accent(f"{url}/admin/")))
    if docs:
        rows.append(("API docs", style.accent(f"{url}/docs")))
    rows.append(("Health", style.accent(f"{url}/health")))
    return _ui.summary(
        style, f"{app} is running", rows, footer=[style.muted("Ctrl-C stops it")]
    )


def announce_when_up(
    out: TextIO,
    style: _ui.Style,
    app: str,
    url: str,
    stop: threading.Event,
    *,
    interval: float = 0.25,
    timeout: float = BANNER_TIMEOUT,
) -> bool:
    """Wait until the app answers ``/health/simple`` (its startup is
    complete), then print :func:`banner` once; ``False`` when ``stop`` came
    first or the app never answered."""
    deadline = time.monotonic() + timeout
    while not stop.is_set() and time.monotonic() < deadline:
        if _answers(f"{url}/health/simple") == 200:
            break
        stop.wait(interval)
    else:
        return False
    if stop.wait(interval):  # let the server's own startup lines land first
        return False
    console = (_answers(f"{url}/admin/") or 500) < 400
    docs = _answers(f"{url}/docs") == 200
    out.write(banner(style, app, url, console=console, docs=docs))
    out.flush()
    return True


def _start_background(
    ctx: Context,
    env: Mapping[str, str],
    processes: Mapping[str, list[str]],
    started: list[_process.Background],
    additions: Mapping[str, Mapping[str, str]],
) -> None:
    """Start each of ``processes`` (name to argv) beside the app server, into
    ``started``, which the caller stops. They get the app server's
    environment (unbuffered, so their lines are not held back by the pipe) and
    the ``additions`` of their name (:func:`background_env`); one that cannot
    start is reported and the others still run."""
    lock = threading.Lock()

    def died(name: str, code: int) -> None:
        ctx.warn(
            f"{name} exited with status {code}; the app keeps running without it "
            f"(its last lines are above, `uv run sandloom {name}` starts it by hand)"
        )

    for name, argv in processes.items():
        try:
            # ``into``: it joins ``started`` as the last step of its own start,
            # so a Ctrl-C cannot land between the start and the list.
            _process.Background(
                name,
                argv,
                env={**env, "PYTHONUNBUFFERED": "1", **additions.get(name, {})},
                cwd=ctx.root,
                out=ctx.out,
                lock=lock,
                died=died,
                into=started,
            )
        except OSError as exc:
            ctx.warn(f"{name} did not start: {exc}")


def _stop_app(child: subprocess.Popen[bytes], deadline: float) -> None:
    """Interrupt the app server like Ctrl-C does and wait for it until
    ``deadline`` (``time.monotonic``); then it is killed."""
    with contextlib.suppress(ProcessLookupError):
        child.send_signal(signal.SIGINT)
    try:
        child.wait(timeout=max(0.0, deadline - time.monotonic()))
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        child.kill()
        child.wait()


#: The signals that ask ``dev run`` to stop everything: SIGTERM, and the hang-up
#: of a closing terminal (a process that handles neither dies without its
#: ``finally``, and the worker it started stays behind).
_STOP_SIGNALS = (
    (signal.SIGTERM,) if sys.platform == "win32" else (signal.SIGTERM, signal.SIGHUP)
)


class _StopClock:
    """When ``dev run`` began to stop, so that the app server and the background
    processes share one grace period (:data:`_process.STOP_GRACE_SECONDS`)."""

    def __init__(self) -> None:
        self.deadline: float | None = None

    def begin(self) -> float:
        if self.deadline is None:
            self.deadline = time.monotonic() + _process.STOP_GRACE_SECONDS
        return self.deadline


def _stop_run(
    child: subprocess.Popen[bytes],
    started: Sequence[_process.Background],
    clock: _StopClock,
) -> None:
    """Stop the app server and ask the background processes to stop."""
    for process in started:
        process.terminate()
    _stop_app(child, clock.begin())


def _record(
    marker: Path | None,
    child: subprocess.Popen[bytes],
    web_started: float,
    started: Sequence[_process.Background],
) -> None:
    """Write the running processes into the run marker (``marker``: none in
    some tests), where :func:`stop_leftovers` of a killed run finds them."""
    if marker is not None:
        _record_children(
            marker,
            {
                "web": (child.pid, web_started),
                **{p.name: (p.child.pid, p.started) for p in started},
            },
        )


#: How often :func:`_wait_app` looks at the stop clock while the app server runs.
_WAIT_STEP = 0.5


def _wait_app(child: subprocess.Popen[bytes], clock: _StopClock) -> int:
    """Wait for the app server to exit. Once a stop began (a signal was
    forwarded to it) it gets until the stop's deadline, then it is killed: a
    server that never finishes its shutdown (an open stream, a keep-alive) must
    not keep ``dev run`` from stopping the background processes."""
    while True:
        deadline = clock.deadline
        step = (
            _WAIT_STEP
            if deadline is None
            else max(0.0, min(_WAIT_STEP, deadline - time.monotonic()))
        )
        try:
            return int(child.wait(timeout=step))
        except subprocess.TimeoutExpired:
            if clock.deadline is not None and time.monotonic() >= clock.deadline:
                child.kill()
                return int(child.wait())


def _serve(
    ctx: Context,
    argv: list[str],
    env: dict[str, str],
    *,
    url: str | None = None,
    background: Mapping[str, list[str]] | None = None,
    additions: Mapping[str, Mapping[str, str]] | None = None,
    marker: Path | None = None,
    announce: Callable[[Sequence[str]], None] | None = None,
) -> int:
    """Run the app server in the foreground and the ``background`` processes
    (name to argv, with the environment ``additions`` adds to each) beside
    it. Ctrl-C, SIGTERM and a hang-up stop all of them, and so does the app
    server exiting; a background process that exits early is reported and the
    app server keeps running. Their pids go into ``marker`` while they run.
    ``announce`` is called with the names of the background processes that
    started, once they have. An app server that does not exit once a stop began
    is killed at the stop's deadline."""
    child = _process.spawn(argv, cwd=ctx.root, env=env)
    web_started = time.time()
    stop = threading.Event()
    started: list[_process.Background] = []
    clock = _StopClock()
    if url is not None:
        threading.Thread(
            target=announce_when_up,
            args=(ctx.out, ctx.style, ctx.identity.app, url, stop),
            daemon=True,
        ).start()

    def _forward(signum: int, _frame: object) -> None:
        # The app server gets SIGTERM whichever signal came: a hang-up would
        # kill it without its own shutdown.
        clock.begin()
        with contextlib.suppress(ProcessLookupError):
            child.send_signal(signal.SIGTERM)
        for process in started:
            process.terminate()

    previous = {signum: signal.signal(signum, _forward) for signum in _STOP_SIGNALS}
    try:
        _record(marker, child, web_started, started)
        _start_background(ctx, env, background or {}, started, additions or {})
        if announce is not None:
            announce([p.name for p in started])
        _record(marker, child, web_started, started)
        return _wait_app(child, clock)
    except KeyboardInterrupt:
        # Ctrl-C is how a person stops the server: a clean stop, exit 0.
        _stop_run(child, started, clock)
        return 0
    except Exception:
        # A failure of ours (a background process that cannot be started for a
        # reason other than the system refusing it) is not a stop: the app
        # server does not stay behind it.
        _stop_run(child, started, clock)
        raise
    finally:
        stop.set()
        try:
            _process.stop_all(started, deadline=clock.deadline)
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)
