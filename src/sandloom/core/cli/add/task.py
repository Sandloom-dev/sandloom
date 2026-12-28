"""``sandloom add task`` — append a ``@task`` or ``@periodic`` function."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import sandloom.core.cli.scaffold_deploy as _deploy
from sandloom.core.cli.scaffold_wiring import project_root
from sandloom.core.descriptors.derived_capabilities import defines_periodic
from sandloom.core.tasks.cron import parse_cron

from .layout import (
    GeneratorError,
    Layout,
    _append,
    _check_name,
    _define_module_site,
    _import_requirement,
    _require_module,
    _with_keyword,
)

# Tier 2 (``__after_first__`` of ``sandloom.sdk.tasks`` and ``.data``): no
# marker in a module's ``tasks.py``, the file these imports are written in.
_OPEN_UOW_IMPORT = "from sandloom.sdk.data import open_uow"

_TASKS_MODULE = "sandloom.sdk.tasks"


def _tasks_import(*names: str) -> str:
    return f"from {_TASKS_MODULE} import {', '.join(sorted(names))}"


def _task_block(module: str, name: str, schedule: str | None) -> str:
    if schedule is None:
        decorator = "@task"
    else:
        args = f'cron="{schedule}", id="{module}.{name.replace("_", "-")}"'
        one = f"@periodic({args})"
        decorator = (
            one if len(one) <= 88 else f"@periodic(\n    {args}\n)"
        )  # ruff format's line length
    if schedule is None:
        doc = (
            "The work of one run. It runs at most once unless the task\n"
            "    declares at_least_once=True (which needs the taskqueue feature\n"
            "    redelivery); then make it harmless to repeat (delete by a\n"
            "    condition, upsert, or claim a durable_inbox key)."
        )
    else:
        doc = (
            "The work of one run. A slot is sent twice only when the slot claim\n"
            "    store is down or in the repeated daylight-saving hour, and it can\n"
            "    be lost (a scheduler killed between claim and send). Make it\n"
            "    harmless to repeat (delete by a condition, upsert, or claim a\n"
            "    durable_inbox key) and let the next run catch up. A worker that\n"
            "    dies mid-run loses the run unless the task declares\n"
            "    at_least_once=True (add the taskqueue feature redelivery next to\n"
            "    periodic)."
        )
    return f'''{decorator}
async def {name}() -> None:
    """{doc}"""
    async with open_uow():
        ...  # db(), await Event(...).publish() and record_audit work here
'''


def _ensure_task_imports(path: Path, decorator: str) -> None:
    """Make an existing ``tasks.py`` import ``open_uow`` and ``decorator``
    (merged into its ``sandloom.sdk.tasks`` import when it has one)."""
    if not path.exists():
        return
    source = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise GeneratorError(f"{path} does not parse ({exc}); fix it first") from exc
    lines = source.split("\n")
    imports = [n for n in tree.body if isinstance(n, ast.Import | ast.ImportFrom)]
    imported = {
        alias.asname or alias.name
        for node in imports
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    existing = next(
        (
            n
            for n in imports
            if isinstance(n, ast.ImportFrom) and n.module == _TASKS_MODULE
        ),
        None,
    )
    shift = 0  # lines the merged import gives back
    if existing is not None and decorator not in imported:
        names = {a.name for a in existing.names if a.asname is None} | {decorator}
        first, last = existing.lineno - 1, existing.end_lineno or existing.lineno
        lines[first:last] = [_tasks_import(*names)]
        shift = (last - first) - 1
    added = [_OPEN_UOW_IMPORT] if "open_uow" not in imported else []
    if existing is None and decorator not in imported:
        added.append(_tasks_import(decorator))
    if added:
        at = max((n.end_lineno or n.lineno for n in imports), default=0) - shift
        lines[at:at] = added
    path.write_text("\n".join(lines), encoding="utf-8")


def _wire_beat(where: Layout, module: str) -> tuple[list[Path], str]:
    """A beat for the module in the microservices profile, or the next step."""
    dotted = where.dotted(module)
    root = project_root(where.module_dir(module))
    deploy = None
    for base in [p for p in (root, root.parent if root else None) if p]:
        candidate = base / "deploy" / _deploy.PROFILE
        if candidate.is_file():
            deploy = candidate
            break
    if deploy is None or root is None:
        return [], (
            f"no deploy/{_deploy.PROFILE}: when you split the app, `sandloom add "
            f"deploy {module} --service <name>` gives the module its beat"
        )
    service = _deploy.service_of(deploy, dotted)
    if service is None:
        return [], (
            f"{dotted} is not deployed in {deploy.name}: run "
            f"`sandloom add deploy {module} --service <name>`; it adds the "
            "module's worker and beat (SANDLOOM-T010)"
        )
    try:
        result = _deploy.refresh(_deploy.Project.find(root, deploy.parent.parent))
    except _deploy.DeployError as exc:
        return (
            [],
            f"{deploy.name} not updated ({exc}): run `sandloom add deploy --refresh`",
        )
    if result.refusals:
        return [], (
            f"{deploy.name} has hand edits inside its generated blocks: run "
            "`sandloom add deploy --refresh` (it shows the diff) to add the beat"
        )
    if result.written:
        return (
            result.written,
            f"{service}-worker / {service}-beat run {dotted}'s schedule",
        )
    return [], f"{service}-beat already runs {dotted}'s schedule"


def add_task(
    module: str, name: str, where: Layout, *, periodic: str | None = None
) -> tuple[list[Path], str | None]:
    """``sandloom add task <m> <name> [--periodic "<cron>"]``: a ``@task`` (or,
    with ``--periodic``, a ``@periodic``) in ``tasks.py`` and, for a periodic
    one, the deploy wiring. Returns the edited files and a note to print."""
    directory = _require_module(where, module)
    _check_name(name, "the task name")
    if periodic is not None:
        try:
            parse_cron(periodic)  # the grammar the scheduler reads, not a field count
        except ValueError as exc:
            raise GeneratorError(
                f"--periodic {periodic!r}: {exc}; expected 5 cron fields "
                "'minute hour day-of-month month day-of-week', e.g. '0 3 * * *'"
            ) from exc
        if '"' in periodic or "\\" in periodic:
            raise GeneratorError(
                f"--periodic {periodic!r}: no quote or backslash in a cron expression"
            )
    path = directory / "tasks.py"
    if path.exists() and re.search(rf"^(async )?def {name}\(", path.read_text(), re.M):
        raise GeneratorError(f"{path} already defines {name}()")
    decorator = "task" if periodic is None else "periodic"
    _ensure_task_imports(path, decorator)  # an existing tasks.py
    header = (
        f'''"""Background tasks of the {module} module (the framework worker '''
        "imports this file).\n\nTask bodies are ``async def``: the worker runs them "
        "on its persistent loop,\nand a unit of work opens with "
        '``open_uow()``."""\n\n'
        f"{_OPEN_UOW_IMPORT}\n{_tasks_import(decorator)}\n\n\n"
    )
    block = _task_block(module, name, periodic)
    edited = [_append(path, block, header=header)]
    declared, declare_note = _declare_taskqueue(
        directory / "__init__.py", periodic=defines_periodic(path)
    )
    edited += declared
    if periodic is None:
        return edited, declare_note
    wired, note = _wire_beat(where, module)
    notes = [n for n in (note, declare_note) if n]
    return edited + wired, "; ".join(notes) or None


#: The declaration ``sandloom add task`` writes (SANDLOOM-C033).
_TASKQUEUE = '"taskqueue"'

_TASKQUEUE_PERIODIC = (
    'CapabilityRequirement("taskqueue", features=frozenset({"periodic"}))'
)

_CAPABILITY_IMPORT = (
    "from sandloom.sdk.module import CapabilityRequirement  "
    "# sandloom: advanced periodic"
)


def _taskqueue_entries(source: str, call: ast.Call, periodic: bool) -> list[str] | None:
    """The ``capabilities=`` entries after declaring the task queue, or
    ``None`` when the existing list is not a plain literal (or already
    declares it as it should be)."""
    keyword = next((k for k in call.keywords if k.arg == "capabilities"), None)
    if keyword is None:
        return [_TASKQUEUE_PERIODIC if periodic else _TASKQUEUE]
    if not isinstance(keyword.value, ast.List | ast.Tuple):
        return None
    entries: list[str] = []
    found = False
    for item in keyword.value.elts:
        segment = ast.get_source_segment(source, item)
        if segment is None:
            return None
        is_string = isinstance(item, ast.Constant) and item.value == "taskqueue"
        is_requirement = (
            isinstance(item, ast.Call)
            and item.args
            and isinstance(item.args[0], ast.Constant)
            and item.args[0].value == "taskqueue"
        )
        if is_requirement:
            return None  # a hand-written requirement: the author's to extend
        if is_string:
            found = True
            if periodic:
                segment = _TASKQUEUE_PERIODIC
            else:
                return None  # already declared
        entries.append(segment)
    if not found:
        entries.append(_TASKQUEUE_PERIODIC if periodic else _TASKQUEUE)
    return entries


def _declare_taskqueue(init: Path, *, periodic: bool) -> tuple[list[Path], str | None]:
    """Declare ``taskqueue`` (with ``periodic`` for a beat hook) in the
    module's ``define_module(capabilities=[...])``, which ``sandloom check``
    asks for (SANDLOOM-C033). A call it cannot rewrite safely (comments
    inside it, a computed list, a hand-written requirement) is left alone and
    the note says what to declare."""
    wanted = _TASKQUEUE_PERIODIC if periodic else f"[{_TASKQUEUE}]"
    manual = (
        f"declare the task queue in {init.parent.name}/__init__.py: "
        f"define_module(..., capabilities=[{wanted.strip('[]')}]) (SANDLOOM-C033)"
    )
    site = _define_module_site(init)
    if site is None:
        return [], manual
    source, tree, statement, call = site
    entries = _taskqueue_entries(source, call, periodic)
    if entries is None:
        has_periodic = "periodic" in (ast.get_source_segment(source, statement) or "")
        return [], (None if has_periodic or not periodic else manual)
    source = _with_keyword(source, statement, call, "capabilities", entries)
    if periodic:
        source = _import_requirement(
            source, tree, "CapabilityRequirement", _CAPABILITY_IMPORT
        )
    init.write_text(source, encoding="utf-8")
    return [init], None
