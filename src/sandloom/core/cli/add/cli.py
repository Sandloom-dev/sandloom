"""CLI parser, dispatch, ``add skills`` and ``add stack``."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

import sandloom.core.cli.scaffold_deploy as _deploy
import sandloom.core.cli.skills as _skills
import sandloom.core.cli.stack_files as _stack_files
import sandloom.core.cli.stack_service as _stack

from .consumer import add_consumer
from .contract import add_contract, add_contract_use
from .event import add_event, event_channel
from .layout import (
    FIELD_TYPES,
    GeneratorError,
    Layout,
    draft_options,
    layout,
    run_generate,
)
from .module import add_module
from .projection import add_projection
from .saga import add_saga
from .task import add_task

_NO_TENANT_HELP = (
    "for an app without tenants: no TenantScoped table (a plain table, no "
    "row-level security) and no tenant_id on the event. Without it the "
    "scaffold is always tenant-scoped (no setting is read)"
)

#: One example per generator, the last line of its ``--help``.
_EXAMPLES: dict[str, str] = {
    "module": "uv run sandloom add module notes",
    "event": "uv run sandloom add event notes NoteArchived "
    "--field note_id:UUID --field reason:str",
    "contract": "uv run sandloom add contract notes summary",
    "contract-use": "uv run sandloom add contract-use billing tenancy.membership.v1",
    "consumer": "uv run sandloom add consumer billing notes.note.created.v1 "
    "--field note_id:UUID",
    "saga": "uv run sandloom add saga orders checkout",
    "projection": "uv run sandloom add projection reports note_counts",
    "task": 'uv run sandloom add task notes purge_old --periodic "0 3 * * *"',
    "stack": "uv run sandloom add stack",
    "skills": "uv run sandloom add skills --agents claude,codex",
}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sandloom add",
        description="Generators that write Sandloom code into the app. Each one "
        "creates or appends files inside a module package, then runs `sandloom "
        "generate` so the generated files are current. Run it from the project "
        "root, or pass --root.",
    )
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="project root")
    sub = parser.add_subparsers(dest="what", required=True)

    def generator(name: str, summary: str) -> argparse.ArgumentParser:
        return sub.add_parser(
            name,
            help=summary,
            description=summary,
            epilog=f"example: {_EXAMPLES[name]}",
        )

    types = ", ".join(FIELD_TYPES)
    module = generator(
        "module",
        "a module under the app's modules package: one example entity (a model, "
        "a route, an event, a migration, tests), or none with --empty",
    )
    module.add_argument("module", help="the new module's name (snake_case)")
    module.add_argument(
        "--entity",
        metavar="NAME",
        help="name the example entity (snake_case; default: item): its model, "
        "table, route, event and tests take the name",
    )
    module.add_argument(
        "--empty",
        action="store_true",
        help="no example entity: the package and its migration chain only (a "
        "module that starts from a model you write, then `sandloom migrate new`)",
    )
    module.add_argument(
        "--settings",
        action="store_true",
        help="also write settings.py (a module settings class, read with "
        "settings_of); a module that needs no setting has none",
    )
    module.add_argument("--no-tenant", action="store_true", help=_NO_TENANT_HELP)
    event = generator(
        "event",
        "append an event class to the module's events.py, with its channel "
        "<module>.<entity>.<verb>.v1 taken from the name",
    )
    event.add_argument("module", help="the module that owns the event")
    event.add_argument(
        "name", help="the event class name, CamelCase (e.g. NoteArchived)"
    )
    event.add_argument(
        "--field",
        action="append",
        default=[],
        metavar="NAME:TYPE",
        help=f"a payload field, as name:type with type one of {types}; repeat "
        "it for each field (default: one <entity>_id: UUID field; the event "
        "also gets tenant_id: UUID, unless --no-tenant)",
    )
    event.add_argument("--no-tenant", action="store_true", help=_NO_TENANT_HELP)
    contract = generator(
        "contract",
        "a @contract provider in the module's contracts.py and its DTO in schemas.py",
    )
    contract.add_argument("module", help="the module that provides the contract")
    contract.add_argument(
        "name",
        help="the contract's name (snake_case): the contract is <module>.<name>.v1",
    )
    use = generator(
        "contract-use",
        "declare that a module consumes a contract and write its stub "
        "before the module's code imports it",
    )
    use.add_argument("module", help="the module that consumes the contract")
    use.add_argument("contract", help="a versioned name, e.g. tenancy.membership.v1")
    consumer = generator(
        "consumer",
        "append a view of another module's event and an @on handler to the "
        "module's consumers.py",
    )
    consumer.add_argument("module", help="the module that consumes the event")
    consumer.add_argument(
        "channel",
        help="the versioned channel to consume, e.g. notes.note.created.v1",
    )
    consumer.add_argument(
        "--field",
        action="append",
        default=[],
        metavar="NAME:TYPE",
        help=f"a field of the view, as name:type with type one of {types}; "
        "repeat it for each field (default: the producer's own fields, read "
        "from its class or its exported schema). With a producer found, the "
        "view keeps its required fields (tenant_id included; a producer class "
        "makes all its fields required), each default as the producer wrote it; "
        "a field the producer does not send is refused",
    )
    consumer.add_argument(
        "--no-tenant",
        action="store_true",
        help="for an app without tenants: a view built from --field alone (no "
        "producer schema found yet) gets no tenant_id. Without it the view "
        "gets tenant_id: UUID, as `add event` writes it",
    )
    saga = generator(
        "saga", "a saga with a typed command step, a stand-in contract and tests"
    )
    saga.add_argument("module", help="the module that owns the saga")
    saga.add_argument("name", help="the saga's name (snake_case)")
    projection = generator(
        "projection",
        "a projection of the module's <name>.saved and <name>.deleted events, "
        "its row model and the migration that creates its table (the rows "
        "always carry tenant_id)",
    )
    projection.add_argument("module", help="the module that owns the projection")
    projection.add_argument("name", help="the projection's name (snake_case)")
    task = generator(
        "task",
        "an idempotent background task in the module's tasks.py, or with "
        "--periodic a task on a beat schedule",
    )
    task.add_argument("module", help="the module that owns the task")
    task.add_argument("name", help="the task's function name (snake_case)")
    task.add_argument(
        "--periodic",
        default=None,
        metavar="CRON",
        help='a beat schedule, e.g. "0 3 * * *" (minute hour dom month dow)',
    )
    # Listed for --help only: main() hands ``deploy`` to its own parser.
    sub.add_parser(
        "deploy",
        add_help=False,
        help="split the app into services (`sandloom add deploy --help`)",
    )
    sub.add_parser(
        "stack",
        help="write the stack's own lines (compose blocks, urls) that `sandloom "
        "new` left for the app's environment: needs the stack's package "
        "(`uv sync` installs it)",
        epilog=f"example: {_EXAMPLES['stack']}",
    )
    skills = sub.add_parser(
        "skills",
        help="write the app's agent skills (.claude/skills, .agents/skills)",
        epilog=f"example: {_EXAMPLES['skills']}",
    )
    skills.add_argument(
        "--force", action="store_true", help="overwrite a skill file you edited"
    )
    skills.add_argument(
        "--agents",
        default=None,
        help="comma-separated coding agents to install for: "
        + ", ".join(a.key for a in _skills.CODING_AGENTS)
        + " (default: the application's recorded choice)",
    )
    skills.add_argument(
        "--choose",
        action="store_true",
        help="ask again which agents to install for (at a terminal)",
    )
    return parser


def add_skills(
    root: Path,
    where: Layout,
    *,
    force: bool = False,
    agents: Sequence[str] | None = None,
) -> list[Path]:
    """``sandloom add skills``: the app's agent files (``sandloom new`` writes them
    too) for ``agents`` (default: the recorded choice): the skills in each
    agent's folder and the module-author contract. A file the framework wrote
    is updated; a file you edited is kept unless ``force``."""
    app = where.modules_package.split(".", 1)[0]
    if not app or where.framework_tree:
        raise GeneratorError(
            "the framework tree has its own skills (.claude/skills); "
            "`sandloom add skills` is for an `sandloom new` application"
        )
    if agents is None:
        agents = _skills.load_record(root)[0] or list(_skills.DEFAULT_AGENTS)
    modules = where.modules_dir.resolve().relative_to(root.resolve()).as_posix()
    written, kept = _skills.write_skills(
        root, app, agents, modules=modules, force=force
    )
    if kept:
        names = ", ".join(str(p.relative_to(root)) for p in kept)
        updated = f"wrote {len(written)} file(s), " if written else ""
        raise GeneratorError(
            f"{updated}kept {names}: you edited it; `sandloom add skills --force` "
            "replaces it with the framework's version"
        )
    return written


def add_stack(root: Path) -> int:
    """``sandloom add stack``: fill the tokens ``sandloom new`` left in the app's
    files (it ran without the stack's package) from the package installed in
    this environment: the stack the app records (``[tool.sandloom] stack``, the
    default one where none is). One line and a status; nothing changes when
    the app is complete."""
    try:
        driver = _stack.stack_choice(_stack_files.recorded(root)).driver
        written = _stack_files.complete(root, _stack.load(driver))
    except (_stack.StackServiceError, OSError) as exc:
        print(f"sandloom add stack: {exc}", file=sys.stderr)
        return 1
    for path in written:
        print(f"  {path}")
    print(
        f"stack files written ({len(written)})"
        if written
        else "the stack's files are already written"
    )
    return 0


def created_names(args: argparse.Namespace) -> list[str]:
    """The module, contracts and events ``sandloom add <what>`` created."""
    if args.what == "module":
        return [args.module]
    if args.what == "event":
        return [event_channel(args.module, args.name)]
    if args.what == "contract":
        return [f"{args.module}.{args.name}.v1"]
    if args.what == "saga":
        return [f"{args.module}.{args.name}_ledger.v1"]
    if args.what == "projection":
        return [
            f"{args.module}.{args.name}.saved.v1",
            f"{args.module}.{args.name}.deleted.v1",
        ]
    return []


def _run(args: argparse.Namespace) -> tuple[list[Path], str | None]:
    where = layout(
        args.root,
        tenant_scoped=not (
            args.what in ("module", "event", "consumer") and args.no_tenant
        ),
    )
    if args.what == "skills":
        agents = _skills.choose_agents(
            args.root,
            args.agents,
            interactive=_skills.stdin_is_interactive(),
            reask=args.choose,
        )
        return add_skills(args.root, where, force=args.force, agents=agents), None
    if args.what == "task":
        return add_task(args.module, args.name, where, periodic=args.periodic)
    if args.what == "module":
        return (
            add_module(
                args.module,
                where,
                with_settings=args.settings,
                entity=args.entity,
                empty=args.empty,
            ),
            None,
        )
    if args.what == "event":
        return add_event(args.module, args.name, where, args.field), None
    if args.what == "contract":
        return add_contract(args.module, args.name, where), None
    if args.what == "contract-use":
        return add_contract_use(args.module, args.contract, where)
    if args.what == "consumer":
        return add_consumer(args.module, args.channel, where, args.field), None
    if args.what == "saga":
        return add_saga(args.module, args.name, where), None
    return add_projection(args.module, args.name, where), None


def main(argv: list[str] | None = None) -> int:
    rest = list(sys.argv[1:] if argv is None else argv)
    if rest[:1] == ["deploy"]:  # its own argument parser (sandloom add deploy --help)
        return _deploy.main(rest[1:])
    parser = _parser()
    args, extra = parser.parse_known_args(rest)
    if args.what == "deploy":  # after --root: sandloom add --root . deploy …
        return _deploy.main(extra)
    if extra:
        parser.error(f"unrecognized arguments: {' '.join(extra)}")
    if args.what == "stack":  # no module to generate, no `sandloom generate` after
        return add_stack(args.root)
    return _generate_and_report(args)


def _generate_and_report(args: argparse.Namespace) -> int:
    try:
        created, note = _run(args)
    except GeneratorError as exc:
        print(f"sandloom add: {exc}", file=sys.stderr)
        return 1
    for path in created:
        print(f"  {path}")
    if args.what == "skills":
        record = _skills.load_record(args.root)[0] or []
        print(f"agents: {', '.join(record)} ({_skills.RECORD})")
        print("" if created else "the app's skills are up to date")
        return 0
    if any(p.name.endswith(".new") for p in created):
        print("\nAn existing file was kept; merge the *.new file by hand.")
    if note:
        print(f"\n{note}")
    code, output = run_generate(args.root, *draft_options(created_names(args)))
    print(output.rstrip())
    if code != 0:
        print(
            "\nsandloom add: the files above were written, but `sandloom generate` "
            "failed: fix what it reports, then run `uv run sandloom generate`.",
            file=sys.stderr,
        )
        return code
    print("\nNext: `sandloom test` (the module's tests and every gate).")
    return 0
