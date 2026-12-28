"""``sandloom dev``: local Postgres and the stack's keyed server without
collisions.

One set of containers per **repository** (the main checkout and its git
worktrees share them), one database and one pair of keyed-server indexes per
**checkout**, one test database per **test run**. The keyed server is the one
the installed driver package describes
(:mod:`sandloom.core.cli.stack_service`)::

    sandloom dev up                   start / check the services, write this
                                      checkout's .env block and .env.test.local
    sandloom dev up --services external --database-url URL --kv-url URL
                                      your own PostgreSQL and keyed server
                                      (Homebrew, Postgres.app): no Docker, kept
                                      in the state
    sandloom dev up --services docker back to the compose project
    sandloom dev status [--json]      services, ports, reachability, URLs
    sandloom dev run [--port N|auto] [--no-reload] [--no-background]
                                      uvicorn for this checkout (its own port:
                                      8000, else the next free, chosen once);
                                      with a required periodic job in the
                                      composition, a worker and a beat too
    sandloom dev reset [--force]      drop and recreate this checkout's database
    sandloom dev down [--all] [--volumes] [--force] [--verbose]
    sandloom dev prune                databases of removed worktrees, stale test
                                      databases, ports of removed repositories
    sandloom dev logs [service] [-f]
    sandloom dev token [--tenant UUID] [--role NAME]... [--user UUID]
                       [--ttl-minutes N] [--quiet]
                                      an access token your app accepts, printed
                                      on stdout; refuses unless ENVIRONMENT is
                                      dev or test (:mod:`sandloom.core.cli.dev.token`)

``up`` is idempotent and safe to run from every agent first thing: a second
``up`` waits for the first (the repository lock) and finds everything up.
Commands that need a database never start the services themselves; they say
so in one line (SANDLOOM-R014). State: ``<git common dir>/sandloom/``
(:mod:`sandloom.core.cli.dev.identity`), locks
(:mod:`sandloom.core.cli.dev.locks`), ports
(:mod:`sandloom.core.cli.dev.ports`), the ``.env`` block
(:mod:`sandloom.core.cli.dev.envfile`). Design:
``design/dev-services/design.md``.
"""

from __future__ import annotations

import argparse
import importlib
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any


def __getattr__(name: str) -> Any:
    if name == "_commands":
        return importlib.import_module("sandloom.core.cli.dev.commands")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sandloom dev",
        description="Local Postgres and Redis for this repository and checkout",
    )
    sub = parser.add_subparsers(dest="action", required=True)
    up = sub.add_parser("up", help="start the services, write this checkout's .env")
    up.add_argument(
        "--recreate",
        action="store_true",
        help="apply a changed deploy/docker-compose.dev.yml to running services",
    )
    up.add_argument(
        "--force",
        action="store_true",
        help="recreate even while other checkouts use the services",
    )
    up.add_argument(
        "--adopt",
        action="store_true",
        help="keep the services of a moved repository or of an old `<app>-dev` "
        "compose project",
    )
    up.add_argument("--no-pull", action="store_true", help="never pull images")
    up.add_argument(
        "--services",
        choices=("docker", "external"),
        default=None,
        help="docker: the compose project (the default); external: PostgreSQL "
        "and Redis you already run (kept for the next commands)",
    )
    # The keyed server is the stack's (Redis, from the sandloom-redis package).
    up.add_argument(
        "--database-url",
        default=None,
        help="with --services external: your PostgreSQL, as a role that may "
        "create databases (default: postgresql://$USER@127.0.0.1:5432/postgres)",
    )
    up.add_argument(
        "--kv-url",
        default=None,
        help="with --services external: your Redis URL (default: the local "
        "server on 127.0.0.1)",
    )
    status = sub.add_parser("status", help="services, ports, URLs")
    status.add_argument("--json", action="store_true", help="machine-readable")
    run = sub.add_parser("run", help="run the app (uvicorn) for this checkout")
    run.add_argument(
        "--port",
        default=None,
        help="a port number, or auto (default: this checkout's port, which the "
        "first `dev up` chose: 8000, else the next free one)",
    )
    run.add_argument(
        "--no-reload",
        action="store_true",
        help="no auto-reload (of the app server; a worker and a beat are never "
        "reloaded)",
    )
    run.add_argument(
        "--no-background",
        action="store_true",
        help="serve the app only: no worker and no beat, even when a module needs "
        "periodic jobs (it prints the commands that start them)",
    )
    reset = sub.add_parser("reset", help="drop and recreate this checkout's database")
    reset.add_argument("--force", action="store_true", help="even while in use")
    down = sub.add_parser("down", help="stop the repository's services")
    down.add_argument(
        "--all", action="store_true", help="even while other checkouts use them"
    )
    down.add_argument(
        "--volumes", action="store_true", help="also delete the data (with --all)"
    )
    down.add_argument(
        "--force", action="store_true", help="even while this checkout uses them"
    )
    down.add_argument(
        "--verbose",
        "--debug",
        dest="verbose",
        action="store_true",
        help="show Docker Compose's own progress",
    )
    sub.add_parser("prune", help="drop what removed worktrees and old runs left")
    token = sub.add_parser(
        "token",
        help="print an access token your app accepts (ENVIRONMENT=dev or test only)",
    )
    token.add_argument(
        "--user",
        type=importlib.import_module("sandloom.core.cli.dev.token").uuid_argument,
        default=None,
        help="the token's subject (default: a fixed dev user)",
    )
    token.add_argument(
        "--tenant",
        type=importlib.import_module("sandloom.core.cli.dev.token").uuid_argument,
        default=None,
        help="grant this tenant (needs a module that assigns tenant grants, "
        "tenancy by default)",
    )
    token.add_argument(
        "--role",
        action="append",
        default=[],
        help="carry this role, repeatable (needs a module that assigns roles, "
        "identity by default)",
    )
    token.add_argument(
        "--ttl-minutes",
        type=int,
        default=None,
        help="how long the token lives (default 60, at most 1440)",
    )
    token.add_argument(
        "--quiet", action="store_true", help="print the token only, nothing on stderr"
    )
    logs = sub.add_parser("logs", help="the services' logs")
    logs.add_argument(
        "service",
        nargs="?",
        help="a service of the compose file (`docker compose config --services`)",
    )
    logs.add_argument("-f", "--follow", action="store_true")
    return parser


def _dispatch(ctx: Any, args: argparse.Namespace) -> int:
    _commands = importlib.import_module("sandloom.core.cli.dev.commands")
    if args.action == "up":
        options = _commands.UpOptions(
            recreate=args.recreate,
            force=args.force,
            adopt=args.adopt,
            pull=not args.no_pull,
            services=args.services,
            database_url=args.database_url,
            kv_url=args.kv_url,
        )
        return int(_commands.up(ctx, options))
    if args.action == "status":
        return int(_commands.status(ctx, as_json=args.json))
    if args.action == "run":
        return int(
            _commands.run(
                ctx,
                port=args.port,
                reload=not args.no_reload,
                background=not args.no_background,
            )
        )
    if args.action == "reset":
        return int(_commands.reset(ctx, force=args.force))
    if args.action == "down":
        ctx.verbose = ctx.verbose or args.verbose
        return int(
            _commands.down(ctx, all_=args.all, volumes=args.volumes, force=args.force)
        )
    if args.action == "prune":
        return int(_commands.prune(ctx))
    if args.action == "token":
        _token = importlib.import_module("sandloom.core.cli.dev.token")
        return int(
            _token.run(
                ctx,
                _token.Request(
                    user=args.user,
                    tenant=args.tenant,
                    roles=tuple(args.role),
                    ttl_minutes=args.ttl_minutes,
                    quiet=args.quiet,
                ),
            )
        )
    return int(_commands.logs(ctx, service=args.service, follow=args.follow))


def _ci(action: str, env: Mapping[str, str]) -> int:
    if action == "up" and env.get("SANDLOOM_TEST_DATABASE_URL"):
        print(
            "sandloom dev up: CI provides the services (CI is set and "
            "SANDLOOM_TEST_DATABASE_URL names the test database); nothing to start"
        )
        return 0
    if action == "token":
        token_mod = importlib.import_module("sandloom.core.cli.dev.token")
        print(f"error: {token_mod.CI_REFUSAL}", file=sys.stderr)
        return 1
    print(
        f"error: `sandloom dev {action}` is for a developer machine; in CI, "
        "provide the services and set SANDLOOM_TEST_DATABASE_URL, "
        "SANDLOOM_TEST_CACHE_URL and SANDLOOM_TEST_BROKER_URL",
        file=sys.stderr,
    )
    return 1


def main(
    argv: list[str] | None = None, *, environ: Mapping[str, str] | None = None
) -> int:
    args = _parser().parse_args(argv)
    _errors = importlib.import_module("sandloom.core.cli.dev.errors")
    env = _errors.environment() if environ is None else environ
    _commands = importlib.import_module("sandloom.core.cli.dev.commands")
    if _commands.in_ci(env) and args.action != "run":
        return _ci(args.action, env)
    _identity = importlib.import_module("sandloom.core.cli.dev.identity")
    _docker = importlib.import_module("sandloom.core.cli.dev.docker")
    _envfile = importlib.import_module("sandloom.core.cli.dev.envfile")
    ctx = _commands.Context(
        identity=_identity.resolve(Path.cwd(), env),
        environ=env,
        interactive=sys.stdin.isatty() and sys.stdout.isatty(),
        verbose=_errors.debug_requested([], env),
    )
    try:
        return _dispatch(ctx, args)
    except _docker.DockerUnavailable as exc:
        print(
            f"error: Docker is not reachable ({exc}). Start Docker, or point the "
            "tests at an existing server with SANDLOOM_TEST_DATABASE_URL",
            file=sys.stderr,
        )
        return 1
    except (_commands.DevError, _envfile.EnvFileChanged) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


__all__ = ["main"]
