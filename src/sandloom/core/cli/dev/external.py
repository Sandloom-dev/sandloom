"""External (user-managed PostgreSQL and keyed server) mode for ``sandloom dev``."""

from __future__ import annotations

import contextlib
import time
from collections.abc import Mapping
from pathlib import Path

from sandloom.core.cli.dev import context as _context
from sandloom.core.cli.dev import services as _services
from sandloom.core.cli.dev.context import (
    NO_KV_URL,
    Context,
    DevError,
    UpOptions,
    _checkout_locks,
    _external_indexes,
    _print_summary,
    checkout_row,
    stack_service,
)
from sandloom.core.cli.dev.state import (
    EXTERNAL,
    CheckoutRow,
    State,
    load_state,
    save_state,
)

# --------------------------------------------------------------------------- #
# up, external: the servers the person already runs
# --------------------------------------------------------------------------- #

_POSTGRES_START = "brew services start postgresql@16; Postgres.app: open it"


def local_login(environ: Mapping[str, str]) -> str:
    """The role Homebrew's and Postgres.app's PostgreSQL create: the login."""
    for key in ("USER", "LOGNAME", "USERNAME"):
        if environ.get(key):
            return environ[key]
    return "postgres"


def local_servers(environ: Mapping[str, str]) -> tuple[str | None, str | None]:
    """The usual local servers that accept a connection: PostgreSQL on
    127.0.0.1:5432 (as the login, Homebrew's default role) and the stack's keyed
    server on its default port. ``None`` for one that does not answer."""
    host = "127.0.0.1"
    stack = stack_service()
    pg = (
        f"postgresql://{local_login(environ)}@{host}:{_services.DEFAULT_PG_PORT}/postgres"
        if _services.tcp_open(host, _services.DEFAULT_PG_PORT, timeout=0.5)
        else None
    )
    keyed = (
        stack.local_url(host)
        if _services.tcp_open(host, stack.local_port, timeout=0.5)
        else None
    )
    return pg, keyed


def external_down(what: str, address: str, problem: str, start: str) -> str:
    """One line: which server does not answer, and what to do."""
    return (
        f"cannot reach your {what} at {address} ({problem}). Start it (Homebrew: "
        f"{start}), or let Docker run both: uv run sandloom dev up --services docker"
    )


def check_external(database_url: str, kv_url: str) -> str | None:
    """Why the two servers cannot serve this app (one line), or ``None``."""
    stack = stack_service()
    try:
        pg = _services.Postgres.from_url(database_url)
        keyed = stack.parse(kv_url)
    except ValueError as exc:
        return str(exc)
    problem = _services.pg_ready(pg)
    if problem is not None:
        return external_down("PostgreSQL", pg.address, problem, _POSTGRES_START)
    problem = stack.problem(keyed)
    if problem is not None:
        return external_down(stack.label, keyed.address, problem, stack.start_command)
    return None


def _external_urls(ctx: Context, state: State, options: UpOptions) -> tuple[str, str]:
    stack = stack_service()
    if state.is_external and not options.kv_url and not state.external.get("kv_url"):
        # An earlier build's state: its server is not named any more, and the
        # indexes of its row were checked empty on that one. Guessing a local
        # server would put them on a server nobody checked.
        raise DevError(NO_KV_URL)
    database = options.database_url or state.external.get("database_url")
    keyed = options.kv_url or state.external.get("kv_url")
    if not database or not keyed:
        found_pg, found_keyed = local_servers(ctx.environ)
        database, keyed = database or found_pg, keyed or found_keyed
    if not database or not keyed:
        missing = (
            "PostgreSQL on 127.0.0.1:5432"
            if not database
            else f"{stack.label} on {stack.local_url('127.0.0.1').partition('://')[2]}"
        )
        raise DevError(
            f"--services external: no {missing} answers; name your servers with "
            "--database-url postgresql://you@host:5432/postgres --kv-url "
            f"{stack.local_url('host')}"
        )
    return database, keyed


def dev_mark(row: CheckoutRow) -> str:
    """The comment external mode puts on the database it creates for ``row``."""
    return _services.DEV_MARK + row.path


def _known_external(ctx: Context, state: State, database_url: str) -> str | None:
    """The database an earlier external ``up`` of this checkout recorded on
    the same server (``None``: none). Builds before the mark created it
    without one; the state is their record."""
    row = state.checkouts.get(str(ctx.root))
    previous = state.external.get("database_url")
    if row is None or not state.is_external or not previous:
        return None
    try:
        same = (
            _services.Postgres.from_url(previous).address
            == _services.Postgres.from_url(database_url).address
        )
    except ValueError:
        return None
    return row.database if same else None


def _claim_external(
    pg: _services.Postgres,
    row: CheckoutRow,
    *,
    created: bool,
    known: str | None,
) -> None:
    """Mark the database just created; adopt an existing one only when it
    carries this checkout's mark (or the state recorded it: an earlier
    build's, then marked now). Anything else belongs to someone else:
    migrations, ``reset`` and ``prune`` would write into or drop it."""
    mark = dev_mark(row)
    if created:
        _services.mark_database(pg, row.database, mark)
        return
    found = _services.database_mark(pg, row.database)
    if found == mark:
        return
    if found is None and known == row.database:
        _services.mark_database(pg, row.database, mark)
        return
    owner = (
        f" (it is marked for {found.removeprefix(_services.DEV_MARK)})"
        if found and found.startswith(_services.DEV_MARK)
        else ""
    )
    raise DevError(
        f"your PostgreSQL at {pg.address} already has a database {row.database} "
        f"that `sandloom dev` did not create for this checkout{owner}; not using "
        "it (migrations, `dev reset` and `dev prune` would write into or drop it). "
        "Rename or drop that database, point --database-url at another server, or "
        "use --services docker"
    )


def _owned_external(ctx: Context, state: State, row: CheckoutRow) -> bool:
    """External mode: whether ``row``'s database carries this checkout's
    mark (Docker mode: always, the compose project's server is ours)."""
    if not state.is_external:
        return True
    return _services.database_mark(ctx.postgres(state), row.database) == dev_mark(row)


#: Key of ``State.external`` while the other checkouts' files still have to be
#: written for the keyed server the state names (saved before the first write,
#: dropped after the last: a run that stopped in between repeats the writes).
REWRITE_PENDING = "rewrite_pending"


def _same_keyed_server(ctx: Context, state: State, previous: str | None) -> bool:
    """Whether the state's keyed server is the one ``previous`` names: ``None``
    (a state that was not external: Docker mode hands indexes out unchecked)
    and an unreadable record name no server."""
    if not previous:
        return False
    try:
        return stack_service().parse(previous).address == ctx.keyed(state).address
    except ValueError:
        return False


def _recheck_indexes_on_new_server(ctx: Context, state: State) -> list[str]:
    """Rows keep the indexes checked empty on the keyed server of their time:
    when ``up`` names another one (a recovery of an earlier build's state, a
    moved server) every row's pair is checked again there, and a pair that
    holds keys is replaced (``reset`` and ``prune`` flush it). Returns the
    paths of the rows that moved."""
    stack = stack_service()
    server = ctx.keyed(state)
    moved: list[str] = []
    for path, row in state.checkouts.items():
        if len(stack.empty_indexes(server, list(row.indexes))) == len(row.indexes):
            continue
        row.cache_index, row.broker_index = _external_indexes(ctx, state, path)
        moved.append(path)
    return moved


def _rewrite_other_checkouts(
    ctx: Context, state: State, *, moved: int, changed: bool
) -> bool:
    """After the state is saved: write the ``.env`` block and
    ``.env.test.local`` of every other existing checkout from it (their files
    still name the earlier server or indexes). A checkout that cannot be
    written is named and left for the next ``dev up``; ``True`` when all were."""
    elsewhere = [p for p in state.checkouts if p != str(ctx.root) and Path(p).is_dir()]
    failed: list[str] = []
    with _checkout_locks(ctx, elsewhere):
        for path in elsewhere:
            try:
                _context.write_checkout_files(ctx, state, state.checkouts[path])
            except DevError as exc:
                failed.append(str(exc))
    if changed:
        ctx.warn(
            f"the keyed server is now {ctx.keyed(state).address}: "
            f"{moved} checkout(s) held keys on their indexes there and were given "
            f"free ones; the .env blocks of {len(elsewhere) - len(failed)} other "
            "checkout(s) were rewritten, restart their running app servers"
        )
    for reason in failed:
        ctx.warn(f"{reason} (left for the next `dev up`)")
    return not failed


def up_external(ctx: Context, options: UpOptions) -> int:
    """``up`` on the person's own servers: no Docker. Checks both, creates
    this checkout's database, writes its ``.env`` block and
    ``.env.test.local`` and keeps the choice in the state."""
    identity = ctx.identity
    with ctx.repo_lock("sandloom dev up"):
        state = load_state(ctx.state_dir)
        if state is None or (state.repository, state.machine) != (
            str(identity.repository),
            identity.machine,
        ):
            state = State(
                repository=str(identity.repository),
                project=identity.project,
                machine=identity.machine,
            )
        database, keyed = _external_urls(ctx, state, options)
        problem = check_external(database, keyed)
        if problem is not None:
            raise DevError(problem)
        known = _known_external(ctx, state, database)
        # Only an external state's rows were checked on its server: Docker mode
        # keeps `external` but hands indexes out unchecked.
        previous_keyed = state.external.get("kv_url") if state.is_external else None
        rewrite = bool(state.external.get(REWRITE_PENDING))
        state.services = EXTERNAL
        state.external = {"database_url": database, "kv_url": keyed}
        changed = bool(state.checkouts) and not _same_keyed_server(
            ctx, state, previous_keyed
        )
        moved = _recheck_indexes_on_new_server(ctx, state) if changed else []
        if changed or rewrite:
            state.external[REWRITE_PENDING] = "1"
        save_state(ctx.state_dir, state)
        # The marker stays until this checkout's files are written too: an `up`
        # interrupted before that leaves it, so the next `up` (from any
        # checkout) writes every block again.
        others_written = (changed or rewrite) and _rewrite_other_checkouts(
            ctx, state, moved=len(moved), changed=changed
        )
        pg = ctx.postgres(state)
        with ctx.checkout_lock(ctx.root):
            row = checkout_row(ctx, state)
            try:
                created = _services.ensure_database(pg, row.database)
                _claim_external(pg, row, created=created, known=known)
            except ctx.errors() as exc:
                raise DevError(
                    f"cannot create the database {row.database} on your PostgreSQL "
                    f"at {pg.address} ({str(exc).strip().splitlines()[0]}): connect "
                    "as a role that may create databases (--database-url)"
                ) from exc
            if created:
                ctx.say(f"created the database {row.database}")
            # The row (its indexes) is saved before its files name them: an `up`
            # stopped after the write leaves the pair reserved, and the next one
            # rewrites this checkout's files with the others'. The marker is
            # still in the state saved here.
            save_state(ctx.state_dir, state)
            notes = _context.write_checkout_files(ctx, state, row)
            if others_written:
                del state.external[REWRITE_PENDING]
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
