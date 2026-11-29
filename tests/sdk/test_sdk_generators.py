"""``sandloom add`` and the 1.0 templates (spec §5.9, §9.1; ledger C-GEN-01..07,
G-SDK-04 / SANDLOOM-T009).

Every generator runs into a fresh ``sandloom new`` app; the result passes ruff,
ruff format, mypy --strict, ``sandloom check`` (the pending 1.0 checks included)
and the beginner-tier pin, and every one of the app's own tests passes.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import APIRouter

from sandloom.core.archcheck import api10_rules
from sandloom.core.archcheck.manifest import load_rules
from sandloom.core.archcheck.runner import PENDING_RULES, run_checks
from sandloom.core.cli import add
from sandloom.core.cli.project import generate_project
from sandloom.core.tests._root_support import redis_free_infra_env
from sandloom.sdk import Contract
from sandloom.sdk.testing import fake_contract
from tools.smoke import split_check


@pytest.fixture(autouse=True)
def _leave_no_probe_app_imported() -> Iterator[None]:
    """A test that imports the generated ``probe`` app (the split smoke does)
    leaves its package in ``sys.modules`` and its root on ``sys.path``; a later
    test generating another ``probe`` app would then import the stale one
    (SANDLOOM-T019 in ``test_project``). Restore both after each test."""
    path = list(sys.path)
    try:
        yield
    finally:
        sys.path[:] = path
        for name in [m for m in sys.modules if m == "probe" or m.startswith("probe.")]:
            del sys.modules[name]


@pytest.fixture(autouse=True)
def _generated_app_children_run_without_redis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ``sandloom generate`` child of ``_app`` boots the generated app,
    whose own selection names the Redis drivers: without ``sandloom-redis``
    (``kernel-without-redis``) those instances are the ``memory`` drivers."""
    for key, value in redis_free_infra_env().items():
        monkeypatch.setenv(key, value)


BACKEND = Path(__file__).resolve().parents[2]
SDK = BACKEND / "src" / "sandloom" / "sdk"
EXAMPLES = BACKEND / "examples"
CELERY_INSTALLED = importlib.util.find_spec("sandloom_celery") is not None


def _app(tmp_path: Path, *, everything: bool = True) -> Path:
    generate_project("probe", tmp_path, sample_module="notes")
    root = tmp_path / "probe"
    if everything:
        where = add.layout(root)
        add.add_module("stats", where)
        # The other two shapes of a module: its own example entity, and none
        # (an empty chain that already passes its own drift test).
        add.add_module("shop", where, entity="purchase_order")
        add.add_module("ledger", where, empty=True)
        add.add_event("notes", "NoteArchived", where, ["note_id:UUID", "reason:str"])
        add.add_contract("stats", "quota", where)
        add.add_consumer("stats", "notes.item.created.v1", where, [])
        add.add_saga("notes", "reserve", where)
        add.add_projection("stats", "board", where)
        if CELERY_INSTALLED:
            # A module with a task requires the ``taskqueue`` capability, and the
            # kernel has no driver of it: the tasks join the generated app where
            # ``sandloom-celery`` is installed (``kernel-without-batteries``);
            # the ``add_task`` generator itself runs on every lane
            # (``test_add_task_*`` below).
            add.add_task("stats", "purge", where, periodic="0 3 * * *")
            add.add_task("stats", "rollup", where, periodic="*/15 * * * *")
            add.add_task("notes", "reindex", where)
        # What `sandloom add` runs last, naming what it created as drafts.
        code, output = add.run_generate(root, *add.draft_options(add.own_modules(root)))
        assert code == 0, output
    return root


# --------------------------------------------------------------------------- #
# Behaviour of each generator
# --------------------------------------------------------------------------- #


def test_add_module_writes_only_inside_the_package(tmp_path: Path) -> None:
    root = _app(tmp_path, everything=False)
    before = {p for p in root.rglob("*") if p.is_file()}
    created = add.add_module("billing_notes", add.layout(root))
    after = {p for p in root.rglob("*") if p.is_file()}
    package = root / "probe" / "modules" / "billing_notes"
    assert after - before == set(created)
    assert all(package in p.parents for p in created)
    with pytest.raises(add.GeneratorError, match="already exists"):
        add.add_module("billing_notes", add.layout(root))
    with pytest.raises(add.GeneratorError, match="snake_case"):
        add.add_module("Bad", add.layout(root))


def test_add_module_lists_items_capped_and_tenant_scoped(tmp_path: Path) -> None:
    """``GET /items``: a capped ``limit`` (``Query(le=...)``) over the
    ``TenantScoped`` table, and a test that covers the cap and the tenant."""
    root = _app(tmp_path, everything=False)
    add.add_module("board", add.layout(root))
    package = root / "probe" / "modules" / "board"
    api = (package / "api.py").read_text()
    assert '@router.get("/items")\nasync def list_items(' in api
    assert "Query(ge=1, le=100)" in api
    assert (
        "class BoardItem(TenantScoped, Base):"
        in (package / "models" / "item.py").read_text()
    )
    assert ".limit(limit)" in (package / "services.py").read_text()
    test = (package / "tests" / "test_board.py").read_text()
    assert "async def test_list_items_is_capped_and_tenant_scoped(" in test
    assert 'params={"limit": 101}' in test and "== 422" in test
    assert "foreign.json() == []" in test


def test_add_module_lists_newest_first_deterministically_in_one_transaction(
    tmp_path: Path,
) -> None:
    """Rows created in ONE transaction (the ``client`` fixture shares one) get
    distinct ``created_at`` and time-ordered ids: the model uses the
    framework's idiom (``created_at: Mapped[CreatedAt]``, which defaults to
    ``clock_timestamp()``, not the transaction timestamp ``now()``, and
    ``default=new_id``, a UUIDv7), the migration says ``clock_timestamp()``;
    the list orders by ``created_at`` then ``id``, and the generated test
    asserts the order."""
    root = _app(tmp_path, everything=False)
    add.add_module("board", add.layout(root))
    package = root / "probe" / "modules" / "board"
    model = (package / "models" / "item.py").read_text()
    assert "from sandloom.sdk import Base, CreatedAt, TenantScoped, new_id" in model
    assert "created_at: Mapped[CreatedAt]" in model
    assert "mapped_column(primary_key=True, default=new_id)" in model
    assert "func.now()" not in model and "uuid4" not in model
    (baseline,) = (package / "migrations" / "versions").glob("*.py")
    assert 'server_default=sa.text("clock_timestamp()")' in baseline.read_text()
    services = (package / "services.py").read_text()
    assert "newest = BoardItem.created_at.desc()" in services
    assert "tie = BoardItem.id.desc()" in services
    assert ".order_by(newest, tie)" in services
    test = (package / "tests" / "test_board.py").read_text()
    assert '[item["title"] for item in listed.json()] == ["c", "b", "a"]' in test


def test_add_module_in_the_framework_tree_is_wired_and_gets_the_kit(
    tmp_path: Path,
) -> None:
    """In the framework tree nothing is left to wire: the module joins
    LOCAL_MODULES and the monolith profile, and its tests get the kit's
    fixtures (client, published) through a one-line conftest."""
    backend = tmp_path
    (backend / "src" / "sandloom").mkdir(parents=True)
    (backend / "pyproject.toml").write_text("[project]\nname = 'x'\n")
    main = backend / "src" / "sandloom" / "local_modules.py"
    main.write_text('LOCAL_MODULES: list[str] = ["gadgets"]\n')
    (backend / ".env.example").write_text('SANDLOOM_MODULES=["sandloom_identity"]\n')
    where = add.Layout(
        modules_dir=backend / "src",
        modules_package="",
        shared_dir=None,
        shared_package=None,
        source_root=backend / "src",
    )
    touched = add.add_module("gizmos", where)
    assert 'LOCAL_MODULES: list[str] = ["gadgets", "gizmos"]' in main.read_text()
    assert '"gizmos"' in (backend / ".env.example").read_text()
    assert {main, backend / ".env.example"} <= set(touched)
    conftest = backend / "src" / "gizmos" / "tests" / "conftest.py"
    assert "from sandloom.sdk.testing.fixtures import *" in conftest.read_text()
    from sandloom.sdk.testing import fixtures

    assert "_sandloom_sdk_kit" in fixtures.__all__  # published() records


def test_add_task_writes_an_idempotent_task_and_its_schedule(tmp_path: Path) -> None:
    root = _app(tmp_path, everything=False)
    where = add.layout(root)
    created, note = add.add_task("notes", "purge", where, periodic="0 3 * * *")
    tasks = root / "probe" / "modules" / "notes" / "tasks.py"
    init = tasks.parent / "__init__.py"
    # The beat hook needs a driver that runs periodic jobs: declared in
    # define_module, as `sandloom check` asks (SANDLOOM-C033).
    assert created == [tasks, init]
    assert (
        'CapabilityRequirement("taskqueue", features=frozenset({"periodic"}))'
        in init.read_text()
    )
    assert (
        "from sandloom.sdk.module import CapabilityRequirement  # sandloom: advanced"
        in (init.read_text())
    )
    created, _ = add.add_task("notes", "rollup", where, periodic="*/15 * * * *")
    assert created == [tasks]  # declared once
    source = tasks.read_text()
    # tier 2 in tasks.py: the imports of `sandloom add task` carry no marker
    assert "from sandloom.sdk.tasks import periodic\n" in source
    assert "# sandloom: advanced" not in source
    assert "async def purge() -> None:" in source
    assert '@periodic(cron="0 3 * * *", id="notes.purge")' in source
    assert '@periodic(cron="*/15 * * * *", id="notes.rollup")' in source
    assert "setup_periodic_tasks" not in source and "shared_task" not in source
    assert "run_async" not in source
    # a plain task joins the existing sandloom.sdk.tasks import
    add.add_task("notes", "reindex", where)
    source = tasks.read_text()
    assert "from sandloom.sdk.tasks import periodic, task\n" in source
    assert "# sandloom: advanced" not in source
    assert source.count("from sandloom.sdk.tasks import") == 1
    assert source.count("from sandloom.sdk.data import open_uow") == 1
    assert "@task\nasync def reindex() -> None:" in source
    assert note and "sandloom add deploy" in note  # no microservices profile here
    with pytest.raises(add.GeneratorError, match="already defines"):
        add.add_task("notes", "purge", where)
    with pytest.raises(add.GeneratorError, match="5 cron fields"):
        add.add_task("notes", "nightly", where, periodic="daily")


def test_add_task_declares_the_task_queue(tmp_path: Path) -> None:
    """A task without a schedule declares ``taskqueue``; a later schedule
    turns it into the ``periodic`` requirement; a ``define_module`` with
    comments inside is left to its author, with a note."""
    root = _app(tmp_path, everything=False)
    where = add.layout(root)
    init = root / "probe" / "modules" / "notes" / "__init__.py"
    created, note = add.add_task("notes", "reindex", where)
    assert init in created and note is None
    assert 'capabilities=["taskqueue"]' in init.read_text()
    add.add_task("notes", "purge", where, periodic="0 3 * * *")
    text = init.read_text()
    assert '"taskqueue"' not in text.replace('CapabilityRequirement("taskqueue"', "")
    assert 'features=frozenset({"periodic"})' in text

    add.add_module("stats", where)
    stats = root / "probe" / "modules" / "stats" / "__init__.py"
    stats.write_text(
        stats.read_text().replace(
            'define_module(__name__, version="0.1.0")',
            'define_module(\n    __name__,\n    version="0.1.0",  # kept\n)',
        )
    )
    before = stats.read_text()
    assert "# kept" in before
    created, note = add.add_task("stats", "rollup", where)
    assert stats not in created and stats.read_text() == before
    assert note and 'capabilities=["taskqueue"]' in note and "SANDLOOM-C033" in note


def test_add_event_appends_and_refuses_an_unparsable_file(tmp_path: Path) -> None:
    root = _app(tmp_path, everything=False)
    where = add.layout(root)
    events = root / "probe" / "modules" / "notes" / "events.py"
    original = events.read_text()
    add.add_event("notes", "NoteShared", where, [])
    text = events.read_text()
    assert text.startswith(original.rstrip("\n"))
    assert 'class NoteShared(Event, channel="notes.note.shared.v1"):' in text
    assert "    note_id: UUID\n    tenant_id: UUID\n" in text
    with pytest.raises(add.GeneratorError, match="lacks"):
        add.add_event("notes", "NoteDated", where, ["on:datetime"])
    events.write_text("class Broken(\n")
    with pytest.raises(add.GeneratorError, match="does not parse"):
        add.add_event("notes", "NoteShared", where, [])
    with pytest.raises(add.GeneratorError, match="CamelCase"):
        add.add_event("notes", "note_shared", where, [])
    with pytest.raises(add.GeneratorError, match="name:type"):
        add.parse_fields(["bad:object"])


# --------------------------------------------------------------------------- #
# --no-tenant: the scaffold is tenant-scoped unless the developer says otherwise
# --------------------------------------------------------------------------- #

_SINGLE_TENANT = (
    "TENANCY_MODE=single\nSINGLE_TENANT_ID=00000000-0000-0000-0000-000000000001\n"
)


def _cli(root: Path, *argv: str) -> list[Path]:
    """``sandloom add <argv>`` as the command line reads it, without the
    ``sandloom generate`` that follows (``add.main`` runs that)."""
    return add._run(add._parser().parse_args(["--root", str(root), *argv]))[0]


def _says_single_everywhere(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A machine that says ``TENANCY_MODE=single``: the process environment and
    the app's ``.env`` / ``.env.test`` (the scaffold must read none of them)."""
    monkeypatch.setenv("TENANCY_MODE", "single")
    monkeypatch.setenv("SINGLE_TENANT_ID", "00000000-0000-0000-0000-000000000001")
    for name in (".env", ".env.test"):
        env = root / name
        text = env.read_text(encoding="utf-8").rstrip("\n")
        env.write_text(f"{text}\n{_SINGLE_TENANT}", encoding="utf-8")


def _files(package: Path) -> dict[str, str]:
    return {
        str(p.relative_to(package)): p.read_text(encoding="utf-8")
        for p in sorted(package.rglob("*.py"))
    }


def test_the_scaffold_ignores_a_machine_that_says_single_tenant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The review repro: a gitignored ``.env`` (or the process environment) with
    ``TENANCY_MODE=single`` must not turn the scaffold of an app that is
    multi-tenant in production into a table without row-level security."""
    monkeypatch.delenv("TENANCY_MODE", raising=False)
    monkeypatch.delenv("SINGLE_TENANT_ID", raising=False)
    plain = tmp_path / "plain"
    plain.mkdir()
    reference = _app(plain, everything=False)
    _cli(reference, "module", "board")
    _cli(reference, "event", "notes", "NoteShared")
    says = tmp_path / "says"
    says.mkdir()
    root = _app(says, everything=False)
    _says_single_everywhere(root, monkeypatch)
    assert add.layout(root).tenant_scoped
    _cli(root, "module", "board")
    _cli(root, "event", "notes", "NoteShared")
    package = root / "probe" / "modules"
    assert _files(package / "board") == _files(
        reference / "probe" / "modules" / "board"
    )
    assert "class BoardItem(TenantScoped, Base):" in (
        package / "board" / "models" / "item.py"
    ).read_text(encoding="utf-8")
    shared = (package / "notes" / "events.py").read_text(encoding="utf-8")
    assert "    note_id: UUID\n    tenant_id: UUID\n" in shared
    assert shared == (
        reference / "probe" / "modules" / "notes" / "events.py"
    ).read_text(encoding="utf-8")


def test_the_sample_module_of_a_new_app_is_tenant_scoped_on_any_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``sandloom new`` (the wizard) scaffolds its starter module through the
    same generator: it never follows the environment either."""
    monkeypatch.setenv("TENANCY_MODE", "single")
    monkeypatch.setenv("SINGLE_TENANT_ID", "00000000-0000-0000-0000-000000000001")
    root = _app(tmp_path, everything=False)
    files = _files(root / "probe" / "modules" / "notes")
    assert "class NotesItem(TenantScoped, Base):" in files["models/item.py"]
    assert "tenant_id" in files["events.py"]


def _generated_app_tenant(test_source: str) -> Any:
    """The ``_app_tenant`` helper of a generated test file, compiled alone."""
    tree = ast.parse(test_source)
    (helper,) = (
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_app_tenant"
    )
    namespace: dict[str, Any] = {"Any": Any, "UUID": uuid.UUID, "uuid4": uuid.uuid4}
    exec(  # noqa: S102 - the generator's own output, a pure function
        compile(ast.Module([helper], type_ignores=[]), "<generated>", "exec"),
        namespace,
    )
    return namespace["_app_tenant"]


def test_the_tenant_scoped_tests_bind_the_tenant_the_apps_mode_expects(
    tmp_path: Path,
) -> None:
    """The sample module's tests pass in an app run with ``TENANCY_MODE=single``
    (the one canonical tenant; any other is 403 ``tenant_mismatch``) as in a
    multi-tenant one, from one scaffold that reads no setting. The helper picks
    the tenant at run time, from the app's own settings; both tests use it, and
    the isolation test asserts the 403 where there is one tenant."""
    from types import SimpleNamespace

    root = _app(tmp_path, everything=False)
    source = (
        root / "probe" / "modules" / "notes" / "tests" / "test_notes.py"
    ).read_text(encoding="utf-8")
    app_tenant = _generated_app_tenant(source)
    canonical = "00000000-0000-0000-0000-000000000001"
    single = SimpleNamespace(
        settings=SimpleNamespace(tenancy_mode="single", single_tenant_id=canonical)
    )
    assert app_tenant(single) == uuid.UUID(canonical)
    assert app_tenant(single) == app_tenant(single)
    multi = SimpleNamespace(
        settings=SimpleNamespace(tenancy_mode="multi", single_tenant_id=None)
    )
    assert isinstance(app_tenant(multi), uuid.UUID)
    assert app_tenant(multi) != app_tenant(multi)
    assert source.count("as_user(tenant_id=_app_tenant(sandloom_core))") == 2
    assert source.count("as_user(tenant_id=uuid4())") == 1  # the other tenant
    assert 'assert foreign.json()["code"] == "tenant_mismatch"' in source
    assert "foreign.json() == []" in source


def test_add_module_with_no_tenant_scaffolds_a_plain_table(tmp_path: Path) -> None:
    """``--no-tenant``: no ``TenantScoped``, no ``tenant_id`` column or index, no
    row-level security, no tenant in the event or its publish, and a test that
    does not mint a tenant."""
    root = _app(tmp_path, everything=False)
    created = _cli(root, "module", "board", "--no-tenant")
    package = root / "probe" / "modules" / "board"
    for path in created:
        if path.suffix == ".py":
            ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    model = (package / "models" / "item.py").read_text(encoding="utf-8")
    assert "class BoardItem(Base):" in model
    assert "TenantScoped" not in model and "tenant_id" not in model
    (baseline,) = (package / "migrations" / "versions").glob("*.py")
    migration = baseline.read_text(encoding="utf-8")
    assert "tenant" not in migration and "rls" not in migration.lower()
    assert 'server_default=sa.text("clock_timestamp()")' in migration
    for name in ("events.py", "services.py", "api.py"):
        assert "tenant" not in (package / name).read_text(encoding="utf-8"), name
    test = (package / "tests" / "test_board.py").read_text(encoding="utf-8")
    assert "as_user(tenant=False)" in test and "foreign" not in test
    assert "async def test_list_items_is_capped(" in test
    assert "tenant_id" not in test
    assert "_app_tenant" not in test and "sandloom_core" not in test


def test_add_module_by_default_is_the_tenant_scoped_scaffold(
    tmp_path: Path,
) -> None:
    root = _app(tmp_path, everything=False)
    _cli(root, "module", "board")
    files = _files(root / "probe" / "modules" / "board")
    assert "class BoardItem(TenantScoped, Base):" in files["models/item.py"]
    assert "tenant_id" in files["events.py"]
    assert "enable_tenant_rls" in "".join(files.values())


def test_add_event_with_no_tenant_adds_no_tenant_id(tmp_path: Path) -> None:
    """The default field list is the entity id alone; a ``tenant_id`` you name
    yourself is still written (a tenant-less event is legal, so is one that
    carries a tenant)."""
    root = _app(tmp_path, everything=False)
    events = root / "probe" / "modules" / "notes" / "events.py"
    _cli(root, "event", "notes", "NoteShared", "--no-tenant")
    text = events.read_text(encoding="utf-8")
    assert 'class NoteShared(Event, channel="notes.note.shared.v1"):' in text
    assert "    note_id: UUID\n\n" in text + "\n"
    shared = text.split("class NoteShared", 1)[1]
    assert "tenant_id" not in shared
    _cli(
        root,
        "event",
        "notes",
        "NoteTagged",
        "--no-tenant",
        "--field",
        "note_id:UUID",
        "--field",
        "tenant_id:UUID",
    )
    tagged = events.read_text(encoding="utf-8").split("class NoteTagged", 1)[1]
    assert "    note_id: UUID\n    tenant_id: UUID\n" in tagged
    ast.parse(events.read_text(encoding="utf-8"))


def test_add_event_by_default_adds_tenant_id(tmp_path: Path) -> None:
    root = _app(tmp_path, everything=False)
    _cli(root, "event", "notes", "NoteShared")
    _cli(
        root,
        "event",
        "notes",
        "NoteTagged",
        "--field",
        "note_id:UUID",
        "--field",
        "tenant_id:UUID",
    )
    text = (root / "probe" / "modules" / "notes" / "events.py").read_text()
    shared = text.split("class NoteShared", 1)[1].split("class NoteTagged", 1)[0]
    assert "    note_id: UUID\n    tenant_id: UUID\n" in shared
    # Named by the author: not added twice.
    assert text.split("class NoteTagged", 1)[1].count("tenant_id") == 1


def test_a_generator_that_has_no_tenant_flag_is_unaffected_by_it(
    tmp_path: Path,
) -> None:
    """``--no-tenant`` belongs to ``module``, ``event`` and ``consumer``: ``projection``
    keys its rows by tenant either way, and ``sandloom add task`` has no such
    flag to read."""
    root = _app(tmp_path, everything=False)
    _cli(root, "module", "board", "--no-tenant")
    _cli(root, "projection", "board", "view")
    assert "tenant_id" in "".join(_files(root / "probe" / "modules" / "board").values())
    with pytest.raises(SystemExit):
        _cli(root, "task", "board", "tidy", "--no-tenant")


def test_sandloom_add_with_no_tenant_generates_and_checks_clean(
    tmp_path: Path,
) -> None:
    """The whole path, as ``sandloom add`` runs it (``main`` runs ``sandloom
    generate`` in a child): a plain module, a tenant-less event, then
    ``generate --check`` agrees."""
    root = _app(tmp_path, everything=False)
    assert add.main(["--root", str(root), "module", "board", "--no-tenant"]) == 0
    assert (
        add.main(["--root", str(root), "event", "board", "ItemArchived", "--no-tenant"])
        == 0
    )
    exported = root / "probe" / "shared" / "events" / "board.item.archived.v1.json"
    schema = json.loads(exported.read_text(encoding="utf-8"))
    assert list(schema["properties"]) == ["item_id"]
    code, output = add.run_generate(root, "--check")
    assert code == 0, output


def test_sandloom_add_module_takes_entity_empty_and_settings(tmp_path: Path) -> None:
    """The command line reaches ``add_module``: ``--entity`` names the example,
    ``--empty`` leaves it out, ``--settings`` writes ``settings.py``; the result
    generates and checks clean."""
    root = _app(tmp_path, everything=False)
    modules = root / "probe" / "modules"
    assert add.main(["--root", str(root), "module", "shop", "--entity", "order"]) == 0
    assert (modules / "shop" / "models" / "order.py").is_file()
    assert not (modules / "shop" / "settings.py").exists()
    assert add.main(["--root", str(root), "module", "ledger", "--empty"]) == 0
    assert not (modules / "ledger" / "api.py").exists()
    assert add.main(["--root", str(root), "module", "tuned", "--settings"]) == 0
    assert (modules / "tuned" / "settings.py").is_file()
    with pytest.raises(SystemExit):
        _cli(root, "event", "shop", "OrderPlaced", "--entity", "order")
    assert (
        add.main(["--root", str(root), "module", "both", "--empty", "--entity", "x"])
        == 1
    )
    assert not (modules / "both").exists()
    code, output = add.run_generate(root, "--check")
    assert code == 0, output


def test_add_consumer_takes_the_producer_schema_or_marks_unverified(
    tmp_path: Path,
) -> None:
    root = _app(tmp_path, everything=False)
    where = add.layout(root)
    add.add_module("stats", where)
    add.add_consumer("stats", "notes.item.created.v1", where, [])
    consumers = (root / "probe" / "modules" / "stats" / "consumers.py").read_text()
    assert "fields of the producer (notes/events.py)" in consumers
    assert "    item_id: UUID\n    tenant_id: UUID\n" in consumers
    # The group name is explicit: renaming the function must not replay the stream.
    assert (
        '@on(ItemCreated, name="on_item_created")\n'
        "async def on_item_created(event: ItemCreated)"
    ) in consumers
    with pytest.raises(add.GeneratorError, match="--field"):
        add.add_consumer("stats", "billing.payment.done.v1", where, [])
    add.add_consumer("stats", "billing.payment.done.v1", where, ["amount:int"])
    text = (root / "probe" / "modules" / "stats" / "consumers.py").read_text()
    assert "# unverified: no producer schema was found" in text


def test_add_consumer_scaffolds_a_redelivery_test(tmp_path: Path) -> None:
    """A consumer comes with the test of its one guarantee: the same event
    delivered twice is applied once (``deliver(..., times=2)``)."""
    root = _app(tmp_path, everything=False)
    where = add.layout(root)
    add.add_module("stats", where)
    created = add.add_consumer("stats", "notes.item.created.v1", where, [])
    tests = root / "probe" / "modules" / "stats" / "tests"
    scaffold = tests / "test_on_item_created.py"
    assert scaffold in created
    text = scaffold.read_text()
    ast.parse(text)
    assert "from ..consumers import ItemCreated" in text
    assert "from uuid import uuid4" in text
    assert "event = ItemCreated(item_id=uuid4(), tenant_id=uuid4())" in text
    assert "deliver(event, times=2, session=db)" in text
    assert "async def test_on_item_created_applies_a_redelivered_event_once(" in text
    assert (tests / "__init__.py").is_file()  # the relative import needs a package
    # `add module` wrote tests/__init__.py: the consumer leaves it alone, no `.new`.
    assert tests / "__init__.py" not in created
    assert list(tests.glob("*.new")) == []
    # A module made before that gets it from the first consumer.
    (tests / "__init__.py").unlink()
    add.add_consumer("stats", "billing.payment.done.v1", where, ["amount:int"])
    assert (tests / "__init__.py").is_file()
    assert list(tests.glob("*.new")) == []
    # A consumer of other field types gets a value per type.
    add.add_module("ledger", where)
    fields = ["amount:int", "paid_at:datetime", "price:Decimal", "ok:bool"]
    add.add_consumer("ledger", "billing.payment.done.v1", where, fields)
    other_tests = root / "probe" / "modules" / "ledger" / "tests"
    other = (other_tests / "test_on_payment_done.py").read_text()
    assert "paid_at=datetime(2026, 1, 1, tzinfo=UTC)" in other
    assert "from datetime import UTC, datetime" in other
    assert 'price=Decimal("1")' in other and "amount=1" in other and "ok=True" in other
    check = [sys.executable, "-m", "ruff", "format", "--check", "--line-length=88"]
    proc = subprocess.run(
        [*check, str(scaffold), str(other_tests / "test_on_payment_done.py")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    # A type the scaffold has no sample for is marked, not guessed.
    unknown = add._consumer_test("Cls", "on_x", [("tags", "list[str]")])
    ast.parse(unknown)
    assert "tags=None,  # a list[str] value for tags" in unknown
    mixed = add._consumer_test("Cls", "on_x", [("tags", "list[str]"), ("n", "int")])
    ast.parse(mixed)  # a comment after one argument does not swallow the next


def test_generate_warns_about_a_consumer_view_its_producer_no_longer_matches(
    tmp_path: Path,
) -> None:
    """``sandloom generate`` reports SANDLOOM-C025 as a warning (exit 0); only
    ``sandloom check`` fails on it."""
    root = _app(tmp_path)
    code, output = add.run_generate(root)
    assert code == 0, output
    assert "C025" not in output  # a view that matches says nothing
    consumers = root / "probe" / "modules" / "stats" / "consumers.py"
    source = consumers.read_text()
    assert "    tenant_id: UUID\n" in source
    consumers.write_text(
        source.replace("    tenant_id: UUID\n", "    tenant_id: UUID\n    ghost: str\n")
    )
    code, output = add.run_generate(root)
    assert code == 0, output  # a warning, never a failure
    assert "warning:" in output and "SANDLOOM-C025" in output, output
    assert "ghost" in output and "stats/consumers.py" in output, output
    code, output = add.run_generate(root, "--check")
    assert "C025" not in output  # --check writes nothing and leaves it to the check
    rules = load_rules(root / "architecture_rules.yml")
    failing = run_checks(rules, only=["event-view-compat"])
    assert [v.code for v in failing] == ["SANDLOOM-C025"]  # the check does fail


def test_an_existing_target_is_never_overwritten(tmp_path: Path) -> None:
    root = _app(tmp_path, everything=False)
    where = add.layout(root)
    sagas = root / "probe" / "modules" / "notes" / "sagas.py"
    sagas.write_text("# hand-written\n")
    created = add.add_saga("notes", "reserve", where)
    assert sagas.read_text() == "# hand-written\n"
    assert sagas.with_name("sagas.py.new") in created


async def test_split_smoke_calls_the_scaffolded_contract(tmp_path: Path) -> None:
    root = _app(tmp_path, everything=False)
    add.add_contract("notes", "lookup", add.layout(root))
    provider = importlib.import_module("probe.modules.notes.contracts").Lookup()
    ref = importlib.import_module(
        "probe.shared.contracts.notes_lookup_v1"
    ).NOTES_LOOKUP_V1
    namespace = {
        "__name__": __name__,
        "router": APIRouter(),
        "CurrentUser": Any,
        "lookup": Contract(ref),
    }
    exec(  # noqa: S102 - execute the repository-owned route fragment the split smoke installs
        split_check._ORDERS_CALL, namespace
    )
    with fake_contract(ref, provider):
        assert await namespace["catalog_ping"](None) == {"catalog": True}


def test_add_contract_writes_the_generated_stub(tmp_path: Path) -> None:
    """The provider in contracts.py, its DTO in the module's schemas.py (the
    provider authors it); ``sandloom generate`` (run by ``sandloom add``)
    writes the stub and the DTO's copy in the shared DTO package."""
    root = _app(tmp_path, everything=False)
    created = add.add_contract("notes", "lookup", add.layout(root))
    package = root / "probe" / "modules" / "notes"
    assert set(created) == {package / "schemas.py", package / "contracts.py"}
    assert "class LookupStatus(BaseModel):" in (package / "schemas.py").read_text()
    assert "from .schemas import LookupStatus" in (package / "contracts.py").read_text()
    stub = root / "probe" / "shared" / "contracts" / "notes_lookup_v1.py"
    code, output = add.run_generate(root)
    assert code == 0, output
    assert "notes_lookup_v1" not in output  # bootstrapped exactly as generated
    text = stub.read_text()
    assert "class NotesLookupV1(Protocol):" in text
    assert "async def record(self, amount: int, operation_key: str) -> int: ..." in text
    assert "async def status(self) -> LookupStatus: ..." in text
    assert "from probe.shared.contracts.notes_dto import LookupStatus" in text
    # An application's stub: the public home, marked advanced (C-GEN-03).
    assert (
        "from sandloom.sdk.contracts import ContractRef"
        "  # sandloom: advanced generated code" in text
    )
    assert "sandloom.core" not in text
    assert (
        "NOTES_LOOKUP_V1: ContractRef[NotesLookupV1] = ContractRef(\n"
        '    "notes.lookup.v1", NotesLookupV1\n)' in text
    )
    copy = (root / "probe" / "shared" / "contracts" / "notes_dto.py").read_text()
    assert copy.startswith("# Generated by `sandloom generate`")
    assert '@dto_copy("probe.modules.notes.schemas:LookupStatus")' in copy
    assert (
        "from sandloom.sdk.contracts import dto_copy"
        "  # sandloom: advanced generated code" in copy
    )
    assert "sandloom.core" not in copy
    # A second contract of the module reuses the file and the import.
    add.add_contract("notes", "ledger", add.layout(root))
    contracts = (package / "contracts.py").read_text()
    assert "from .schemas import LedgerStatus, LookupStatus" in contracts
    assert contracts.count("from sandloom.sdk import command, contract") == 1
    code, output = add.run_generate(root)
    assert code == 0, output
    copy = (root / "probe" / "shared" / "contracts" / "notes_dto.py").read_text()
    assert "class LookupStatus(BaseModel):" in copy
    assert "class LedgerStatus(BaseModel):" in copy


def test_add_contract_in_a_module_tree_writes_the_module_local_home(
    tmp_path: Path,
) -> None:
    """A tree of top-level module packages has no shared package: the stub and
    the DTO copy of a contract the module provides go into the module's own
    ``_generated/contracts/`` (ADR-0013 decision 1, C-GEN-03), and a saga of the
    module imports them from there. The kernel gets none."""
    backend = tmp_path
    (backend / "src" / "sandloom").mkdir(parents=True)
    (backend / "pyproject.toml").write_text("[project]\nname = 'x'\n")
    (backend / "src" / "sandloom" / "local_modules.py").write_text(
        "LOCAL_MODULES: list[str] = []\n"
    )
    where = add.Layout(
        modules_dir=backend / "src",
        modules_package="",
        shared_dir=None,
        shared_package=None,
        source_root=backend / "src",
    )
    add.add_module("tidy", where)
    add.add_saga("tidy", "sweep", where)
    home = backend / "src" / "tidy" / "_generated" / "contracts"
    assert (home.parent / "__init__.py").read_text().startswith('"""Generated')
    stub = (home / "tidy_sweep_ledger_v1.py").read_text()
    assert "from sandloom.sdk.contracts import ContractRef" in stub
    assert "sandloom.core" not in stub
    sagas = (backend / "src" / "tidy" / "sagas.py").read_text()
    assert "from tidy._generated.contracts.tidy_sweep_ledger_v1 import" in sagas
    assert not (backend / "src" / "sandloom" / "shared").exists()


def test_sandloom_add_runs_generate_at_the_end(tmp_path: Path) -> None:
    """``sandloom add`` leaves the generated files current (C-GEN-15)."""
    root = _app(tmp_path, everything=False)
    assert add.main(["--root", str(root), "contract", "notes", "lookup"]) == 0
    assert (root / "probe" / "shared" / "contracts" / "notes_lookup_v1.py").is_file()
    assert (root / "probe" / "shared" / "contracts" / "notes_dto.py").is_file()
    code, output = add.run_generate(root)
    assert code == 0 and "wrote" not in output, output  # nothing left to write


def test_add_projection_chains_its_migration_after_the_head(tmp_path: Path) -> None:
    root = _app(tmp_path, everything=False)
    created = add.add_projection("notes", "board", add.layout(root))
    migration = next(p for p in created if "versions" in p.parts)
    assert (
        'down_revision: str | Sequence[str] | None = "0001_notes"'
        in migration.read_text()
    )
    # Numbered like every other revision of the chain, not a name made up here.
    assert migration.name == "0002_notes_board_projection.py"
    assert 'revision: str = "0002_notes"' in migration.read_text()


def test_migrate_new_adds_row_level_security_to_new_tenant_tables(
    tmp_path: Path,
) -> None:
    """``sandloom migrate new`` post-processes the autogenerated revision (§5.6)."""
    from sandloom.core.cli import migrate_rls

    revision = tmp_path / "0002_x.py"
    revision.write_text(
        '"""x"""\n'
        "import sqlalchemy as sa\n"
        "from alembic import op\n\n\n"
        "def upgrade() -> None:\n"
        '    op.create_table("m_rows", sa.Column("id", sa.Uuid()))\n'
        '    op.create_table("m_global", sa.Column("id", sa.Uuid()))\n'
        '    op.create_table("m_sys", sa.Column("id", sa.Uuid()))\n\n\n'
        "def downgrade() -> None:\n"
        '    """Downgrade."""\n'
        '    op.drop_table("m_sys")\n'
        '    op.drop_table("m_global")\n'
        '    op.drop_table("m_rows")\n'
    )
    covered = migrate_rls.add_tenant_rls(revision, {"m_rows": False, "m_sys": True})
    assert covered == ["m_rows", "m_sys"]
    text = revision.read_text()
    compile(text, str(revision), "exec")
    assert migrate_rls.RLS_IMPORT in text
    assert (
        'enable_tenant_rls(op, "m_sys", system_access=True, if_configured=True)' in text
    )
    upgrade, downgrade = text.split("def downgrade")
    assert 'enable_tenant_rls(op, "m_rows", if_configured=True)' in upgrade
    assert "m_global" not in text.split("enable_tenant_rls", 1)[1].split("def")[0]
    assert downgrade.index("disable_tenant_rls") < downgrade.index("op.drop_table")
    assert migrate_rls.add_tenant_rls(revision, {}) == []


# --------------------------------------------------------------------------- #
# The beginner-tier pin (SANDLOOM-T009)
# --------------------------------------------------------------------------- #


def _modules_dir(py: Path) -> Path:
    """The ``modules`` directory above ``py``, as an app's manifest names it. A
    file under none has no module root: its own directory stands in, so no tier 2
    name is free there."""
    return next((p for p in py.parents if p.name == "modules"), py.parent)


def _tier_problems(paths: list[Path]) -> list[str]:
    beginner = api10_rules.beginner_names(SDK)
    after_first = api10_rules.after_first_names(SDK)
    return [
        f"{py}: {problem}"
        for py in api10_rules.iter_python(paths)
        for problem in api10_rules.find_beginner_tier_problems(
            py, beginner, after_first, _modules_dir(py)
        )
    ]


def test_the_beginner_tier_is_the_29_names() -> None:
    """Tier 1 is 29 names (owner, 2026-11-24): 24 code names and 5 for tests.

    The 1.0 spec taught 27 (26 since KB-34, which moved the four domain atoms
    ``Subscribed``, ``SubscriptionActive``, ``Credits`` and ``OrgRole`` into the
    consumer's generated stub), plus ``new_id`` and ``CreatedAt`` (the id and
    timestamp idiom of every generated model, 2026-10-27) and ``UtcDateTime``
    (the type SANDLOOM-C029 asks for on every other time column, 2026-11-05).
    dx-module-less-boilerplate added ``NotFound``, ``Conflict``, ``Refused``,
    ``UpdatedAt``, ``bind_tenant`` and ``Account``, and took ``Owner``,
    ``authorize_resource`` and ``fake_access_fact`` out again: each is used in
    too few modules to be free anywhere. Sagas, projections and tasks are tier 2
    (free in the file made for them), not tier 1."""
    beginner = api10_rules.beginner_names(SDK)
    code = beginner["sandloom.sdk"]
    testing = beginner["sandloom.sdk.testing"] | beginner["sandloom.sdk.testing.plugin"]
    assert len(code) == 24 and len(testing) == 5
    assert len(code | testing) == 29
    assert testing == {"client", "as_user", "published", "deliver", "fake_contract"}
    assert {"new_id", "CreatedAt", "UtcDateTime"} <= code
    assert {"NotFound", "Conflict", "Refused", "UpdatedAt", "bind_tenant"} <= code
    assert "Account" in code
    assert not {"Owner", "authorize_resource", "fake_access_fact"} & (code | testing)
    for module in ("sagas", "projections", "tasks"):
        assert beginner[f"sandloom.sdk.{module}"] == set()


def test_tier_2_is_the_twelve_names_of_the_three_files_that_add_writes() -> None:
    after_first = api10_rules.after_first_names(SDK)
    flat = {
        (file, name)
        for files in after_first.values()
        for file, names in files.items()
        for name in names
    }
    assert flat == {
        ("sagas.py", name)
        for name in ("Saga", "SagaContext", "step", "local_step", "start_saga")
    } | {
        ("projections.py", name)
        for name in ("Projection", "SourceGroup", "full_state", "tombstone")
    } | {("tasks.py", name) for name in ("task", "periodic", "open_uow")}
    assert len(flat) == 12


def test_generated_code_uses_only_the_beginner_tier(tmp_path: Path) -> None:
    root = _app(tmp_path)
    assert _tier_problems([root]) == []


def test_examples_importing_the_sdk_stay_in_the_beginner_tier() -> None:
    """The pin covers every example file that imports ``sandloom.sdk`` (the
    examples migrate to it at hand-off H3)."""
    files = [
        py
        for py in api10_rules.iter_python([EXAMPLES])
        if "sandloom.sdk" in py.read_text(encoding="utf-8")
    ]
    assert _tier_problems(files) == []


def test_the_pin_reports_an_unmarked_advanced_name(tmp_path: Path) -> None:
    py = tmp_path / "m.py"
    py.write_text(
        "from sandloom.sdk import db, define_module\n"
        "from sandloom.sdk.web import DbSession\n"
        "from sandloom.sdk.data import open_uow  # sandloom: advanced a block unit\n"
        "from sandloom.sdk.sagas import Saga\n"
        "import sandloom.sdk.tenant\n"
    )
    problems = _tier_problems([py])
    assert len(problems) == 3
    assert "DbSession" in problems[0]
    # tier 2 outside the module file made for it: named as such
    assert "Saga" in problems[1] and "tier 2" in problems[1]
    assert "sandloom.sdk.tenant" in problems[2]


# --------------------------------------------------------------------------- #
# Generated apps are green
# --------------------------------------------------------------------------- #


def _run(argv: list[str], cwd: Path, env: dict[str, str] | None = None) -> str:
    proc = subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=600,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc.stdout


@pytest.mark.slow
def test_a_fully_generated_app_passes_the_static_gates(tmp_path: Path) -> None:
    root = _app(tmp_path)
    python = sys.executable
    _run([python, "-m", "ruff", "check", "--no-fix", "--no-cache", "."], root)
    _run([python, "-m", "ruff", "format", "--check", "--no-cache", "."], root)
    env = {**os.environ, "MYPYPATH": str(root)}
    _run([python, "-m", "mypy", "--no-incremental", "probe"], root, env)
    rules = load_rules(root / "architecture_rules.yml")
    errors = [
        v.format(root) for v in run_checks(rules, pending=True) if v.severity == "error"
    ]
    assert errors == [], errors
    assert set(PENDING_RULES) <= {*api10_rules.SEVERITY}


@pytest.mark.slow
@pytest.mark.integration
@pytest.mark.parametrize("tenancy_mode", ["multi", "single"])
def test_a_fully_generated_app_passes_its_tests_up_to_the_h1_stubs(
    tmp_path: Path, tenancy_mode: str
) -> None:
    """Migrations apply on a fresh database and every test of the app passes
    (H1 landed: ``db()`` and model E are the kernel's; no failure allowed),
    in an app run with ``TENANCY_MODE=multi`` and ``TENANCY_MODE=single``: the
    sample module's tests bind the tenant the app's mode expects.
    The name is kept for the ledger (C-GEN-06)."""
    import psycopg2
    from sqlalchemy.engine import make_url

    from sandloom.core.testing.ownership import OWNER_ENV, current_owner
    from sandloom.core.testing.workers import worker_env_values

    env_test = worker_env_values(BACKEND / ".env.test")
    test_env = {**env_test, **os.environ}
    test_url = str(test_env.get("DATABASE_URL") or "")
    base = make_url(test_url.replace("+asyncpg", ""))
    if base.get_backend_name() != "postgresql":
        pytest.skip("needs the Postgres test service")
    dbname = f"{base.database}_gen_{uuid.uuid4().hex[:8]}"
    admin = {
        "host": base.host,
        "port": base.port,
        "user": base.username,
        "password": base.password,
        "dbname": base.database,
    }
    try:
        conn = psycopg2.connect(**admin)
    except psycopg2.OperationalError:
        pytest.skip("Postgres test service not reachable")
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(f'CREATE DATABASE "{dbname}"')
    conn.close()
    try:
        root = _app(tmp_path)
        url = base.set(database=dbname, drivername="postgresql+asyncpg")
        async_url = url.render_as_string(hide_password=False)
        lines = []
        for line in (root / ".env.test").read_text().splitlines():
            key = line.split("=", 1)[0]
            if key == "DATABASE_URL":
                line = f"DATABASE_URL={async_url}"
            elif key == "INFRA" and test_env.get("INFRA"):
                line = f"INFRA='{test_env['INFRA']}'"
            lines.append(line)
        (root / ".env.test").write_text("\n".join(lines) + "\n")
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("SANDLOOM_", "PYTEST_")) and k != "INFRA"
        }
        env[OWNER_ENV] = current_owner()
        env.update(redis_free_infra_env())
        env["TENANCY_MODE"] = tenancy_mode
        if tenancy_mode == "single":
            env["SINGLE_TENANT_ID"] = "00000000-0000-0000-0000-000000000001"
        migrate_env = {
            **env,
            "PYTHONPATH": str(root),
            "ENVIRONMENT": "test",
            "DATABASE_URL": async_url,
            "INFRA": str(test_env.get("INFRA") or ""),
            "JWT_SECRET": "x" * 40,
            "SANDLOOM_COMPOSITION_ROOT": "probe.asgi",
            "CONTRACT_DTO_PACKAGES": json.dumps(["probe.shared"]),
            "EVENT_BUS_BACKEND": "memory",
        }
        _run(
            [
                sys.executable,
                "-m",
                "sandloom.core.cli.migrate",
                "upgrade-all",
                "--apply",
            ],
            root,
            migrate_env,
        )
        report = tmp_path / "report.xml"
        subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
             f"--junitxml={report}"],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=600,
        )  # fmt: skip
        cases = re.findall(
            r"<testcase (.*?)(?:/>|>(.*?)</testcase>)", report.read_text(), re.S
        )
        passed = sum(
            1 for _, body in cases if "<failure" not in body and "<error" not in body
        )
        unexpected = [
            f"{attrs}: {body[:1500]}"
            for attrs, body in cases
            if "<failure" in body or "<error" in body
        ]
        assert unexpected == [], "\n".join(unexpected)
        assert passed == len(cases) and passed >= 4
    finally:
        conn = psycopg2.connect(**admin)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)')
        conn.close()


@pytest.mark.slow
@pytest.mark.integration
def test_migration_drift_names_the_module_and_the_fix(tmp_path: Path) -> None:
    """``sandloom migrate drift`` (SANDLOOM-T006): a generated app is at its models; a
    model column without its revision fails naming the module and the fix.
    Only a scratch database is written (created and dropped by the check)."""
    from sqlalchemy.engine import make_url

    from sandloom.core.testing.ownership import OWNER_ENV, current_owner
    from sandloom.core.testing.workers import worker_env_values

    env_test = worker_env_values(BACKEND / ".env.test")
    test_env = {**env_test, **os.environ}
    test_url = str(test_env.get("DATABASE_URL") or "")
    if make_url(test_url or "sqlite://").get_backend_name() != "postgresql":
        pytest.skip("needs the Postgres test service")
    root = _app(tmp_path, everything=False)
    env = {
        **{
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("SANDLOOM_", "PYTEST_")) and k != "INFRA"
        },
        **redis_free_infra_env(),
        OWNER_ENV: current_owner(),
        "PYTHONPATH": str(root),
        "ENVIRONMENT": "test",
        "DATABASE_URL": test_url,
        "INFRA": str(test_env.get("INFRA") or ""),
        "JWT_SECRET": "x" * 40,
        "SANDLOOM_COMPOSITION_ROOT": "probe.asgi",
        "CONTRACT_DTO_PACKAGES": json.dumps(["probe.shared"]),
        "EVENT_BUS_BACKEND": "memory",
    }
    drift = [sys.executable, "-m", "sandloom.core.cli.migrate", "drift"]
    assert "migration drift: none (1 module chain(s)" in _run(drift, root, env)

    model = root / "probe" / "modules" / "notes" / "models" / "item.py"
    text = model.read_text()
    column = "    title: Mapped[str] = mapped_column(String(255))\n"
    assert column in text
    model.write_text(
        text.replace(
            column, column + "    color: Mapped[str] = mapped_column(String(16))\n"
        )
    )
    proc = subprocess.run(
        drift, cwd=root, env=env, capture_output=True, text=True, timeout=600
    )
    out = proc.stdout + proc.stderr
    assert proc.returncode == 1, out
    assert "probe.modules.notes: models differ from the migration chain head" in out
    assert "[SANDLOOM-T006]" in out and "add_column" in out
    assert 'sandloom migrate new probe.modules.notes "<message>"' in out


def test_add_help_lists_deploy(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        add.main(["--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "deploy" in out.split("positional arguments:")[0]
    assert "sandloom add deploy --help" in out


# --------------------------------------------------------------------------- #
# A consumer stub before its first use (an app: stubs in <app>/shared/contracts)
# --------------------------------------------------------------------------- #

_STUB_IMPORT = (
    "from probe.shared.contracts.stats_quota_v1 import STATS_QUOTA_V1  # noqa: F401\n"
)


def _app_with_provider(tmp_path: Path) -> tuple[Path, add.Layout]:
    """An app whose ``stats`` module provides ``stats.quota.v1`` (generated)."""
    root = _app(tmp_path, everything=False)
    where = add.layout(root)
    add.add_module("stats", where)
    add.add_contract("stats", "quota", where)
    code, output = add.run_generate(root, *add.draft_options(add.own_modules(root)))
    assert code == 0, output
    return root, where


def test_generate_writes_the_stub_a_module_imports_before_it_exists(
    tmp_path: Path,
) -> None:
    root, where = _app_with_provider(tmp_path)
    add.add_module("reports", where)
    shared = root / "probe" / "shared" / "contracts"
    (shared / "stats_quota_v1.py").unlink()
    init = root / "probe" / "modules" / "reports" / "__init__.py"
    init.write_text(_STUB_IMPORT + init.read_text(), encoding="utf-8")
    code, output = add.run_generate(root)
    assert code == 0, output
    assert "No module named" not in output
    assert (shared / "stats_quota_v1.py").is_file()


def test_generate_refuses_an_import_no_provider_declares_naming_the_file(
    tmp_path: Path,
) -> None:
    root = _app(tmp_path, everything=False)
    add.add_module("reports", add.layout(root))
    init = root / "probe" / "modules" / "reports" / "__init__.py"
    init.write_text(
        "from probe.shared.contracts.ghost_thing_v1 import GHOST\n" + init.read_text(),
        encoding="utf-8",
    )
    code, output = add.run_generate(root)
    assert code != 0
    assert "SANDLOOM-T018" in output
    assert "reports/__init__.py:1" in output
    assert "no importable provider declares a contract" in output


def test_add_contract_use_declares_and_writes_the_stub_at_once(
    tmp_path: Path,
) -> None:
    root, where = _app_with_provider(tmp_path)
    add.add_module("reports", where)
    stub = root / "probe" / "shared" / "contracts" / "stats_quota_v1.py"
    stub.unlink()
    created, note = add.add_contract_use("reports", "stats.quota.v1", where)
    assert note is None
    init = root / "probe" / "modules" / "reports" / "__init__.py"
    assert init in created and stub in created
    text = init.read_text(encoding="utf-8")
    assert 'consumes=[ContractRequirement("stats.quota.v1")]' in text
    assert "import ContractRequirement" in text
    # The project's ruff (88 columns) passes the import line, marker included.
    assert "# sandloom: advanced" in text
    assert max(len(line) for line in text.splitlines()) <= 88
    # Again: nothing is declared twice and the stub is not rewritten.
    again, note = add.add_contract_use("reports", "stats.quota.v1", where)
    assert again == [] and note is None
    assert init.read_text(encoding="utf-8").count("stats.quota.v1") == 1
    # The module imports the stub at once, and generate passes.
    init.write_text(_STUB_IMPORT + init.read_text(), encoding="utf-8")
    code, output = add.run_generate(root)
    assert code == 0, output


def test_add_contract_use_refuses_what_it_cannot_serve(tmp_path: Path) -> None:
    root, where = _app_with_provider(tmp_path)
    add.add_module("reports", where)
    init = root / "probe" / "modules" / "reports" / "__init__.py"
    before = init.read_text(encoding="utf-8")
    with pytest.raises(add.GeneratorError, match="not a versioned contract name"):
        add.add_contract_use("reports", "stats.quota", where)
    with pytest.raises(add.GeneratorError, match="no importable provider"):
        add.add_contract_use("reports", "ghost.thing.v1", where)
    with pytest.raises(add.GeneratorError, match="provides stats.quota.v1 itself"):
        add.add_contract_use("stats", "stats.quota.v1", where)
    with pytest.raises(add.GeneratorError, match="kernel contract family"):
        add.add_contract_use("reports", "stats.claims.v1", where)
    with pytest.raises(add.GeneratorError, match="no module"):
        add.add_contract_use("nobody", "stats.quota.v1", where)
    assert init.read_text(encoding="utf-8") == before


# --------------------------------------------------------------------------- #
# Released marks (ADR-0017): a draft changes freely, a released one is strict
# --------------------------------------------------------------------------- #


def _snapshot(root: Path, module: str, name: str) -> dict[str, Any]:
    path = root / "probe" / "modules" / module / name
    return dict(json.loads(path.read_text(encoding="utf-8")))


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, old
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def _provider_app(tmp_path: Path) -> Path:
    """An app whose ``stats`` module provides the contract ``stats.quota.v1``
    and whose ``notes`` module produces ``notes.note.archived.v1``."""
    root, where = _app_with_provider(tmp_path)
    add.add_event("notes", "NoteArchived", where, ["note_id:UUID", "reason:str"])
    code, output = add.run_generate(root)
    assert code == 0, output
    return root


_DROP_RECORD = (
    '    @command(idempotency_key="operation_key")\n'
    "    async def record(self, amount: int, operation_key: str) -> int:\n"
    "        return amount\n"
)


def test_a_new_project_starts_as_drafts(tmp_path: Path) -> None:
    root = _provider_app(tmp_path)
    assert _snapshot(root, "stats", "contracts.snapshot.json")["released"] == {}
    assert _snapshot(root, "notes", "module.snapshot.json")["released"] == {}
    exported = root / "probe" / "shared" / "events" / "notes.note.archived.v1.json"
    assert json.loads(exported.read_text(encoding="utf-8"))["x-sandloom-released"] == 0


def test_a_draft_contract_and_event_change_freely(tmp_path: Path) -> None:
    root = _provider_app(tmp_path)
    contracts = root / "probe" / "modules" / "stats" / "contracts.py"
    _edit(contracts, _DROP_RECORD, "")
    events = root / "probe" / "modules" / "notes" / "events.py"
    _edit(events, "    reason: str\n", "")
    code, output = add.run_generate(root)
    assert code == 0, output
    methods = _snapshot(root, "stats", "contracts.snapshot.json")["contracts"]
    assert "record" not in methods["stats.quota.v1"]["methods"]
    schema = _snapshot(root, "notes", "module.snapshot.json")["events"]
    assert "reason" not in schema["notes.note.archived.v1"]["properties"]


def test_release_marks_everything_and_a_breaking_change_is_then_refused(
    tmp_path: Path,
) -> None:
    root = _provider_app(tmp_path)
    code, output = add.run_generate(root, "--release")
    assert code == 0, output
    released = _snapshot(root, "stats", "contracts.snapshot.json")["released"]
    assert released == {"stats.quota.v1": 1}
    events = _snapshot(root, "notes", "module.snapshot.json")["released"]
    assert events == {"notes.note.archived.v1": 1, "notes.item.created.v1": 1}
    exported = root / "probe" / "shared" / "events" / "notes.note.archived.v1.json"
    assert json.loads(exported.read_text(encoding="utf-8"))["x-sandloom-released"] == 1
    # A plain generate changes no mark.
    assert add.run_generate(root)[0] == 0
    assert _snapshot(root, "stats", "contracts.snapshot.json")["released"] == released
    # A breaking change of the released contract and event is T004 / T005.
    _edit(root / "probe" / "modules" / "stats" / "contracts.py", _DROP_RECORD, "")
    _edit(root / "probe" / "modules" / "notes" / "events.py", "    reason: str\n", "")
    code, output = add.run_generate(root)
    assert code == 1, output
    assert "SANDLOOM-T004" in output and "SANDLOOM-T005" in output
    assert "--new-major" in output
    assert "nothing was written" in output


def test_a_compatible_change_of_a_released_contract_moves_its_revision(
    tmp_path: Path,
) -> None:
    root = _provider_app(tmp_path)
    assert add.run_generate(root, "--release")[0] == 0
    _edit(
        root / "probe" / "modules" / "stats" / "contracts.py",
        _DROP_RECORD,
        _DROP_RECORD + "\n    async def peek(self) -> QuotaStatus:\n"
        "        return QuotaStatus(ready=True)\n",
    )
    code, output = add.run_generate(root)
    assert code == 0, output
    snapshot = _snapshot(root, "stats", "contracts.snapshot.json")
    assert snapshot["released"] == {"stats.quota.v1": 2}
    assert "peek" in snapshot["contracts"]["stats.quota.v1"]["methods"]
    # Generated again: the revision does not move without a change.
    assert add.run_generate(root)[0] == 0
    assert _snapshot(root, "stats", "contracts.snapshot.json")["released"] == {
        "stats.quota.v1": 2
    }


def test_a_contract_added_after_a_release_is_a_draft(tmp_path: Path) -> None:
    root = _provider_app(tmp_path)
    assert add.run_generate(root, "--release")[0] == 0
    add.add_contract("stats", "limit", add.layout(root))
    assert add.run_generate(root)[0] == 0
    released = _snapshot(root, "stats", "contracts.snapshot.json")["released"]
    assert released == {"stats.quota.v1": 1}  # stats.limit.v1 is a draft


def test_a_snapshot_written_before_the_marks_counts_as_released(
    tmp_path: Path,
) -> None:
    """The upgrade rule: no ``released`` key, so everything in the file was
    protected and stays so."""
    root = _provider_app(tmp_path)
    for module, name in (
        ("stats", "contracts.snapshot.json"),
        ("notes", "module.snapshot.json"),
    ):
        path = root / "probe" / "modules" / module / name
        doc = json.loads(path.read_text(encoding="utf-8"))
        del doc["released"]
        path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")
    _edit(root / "probe" / "modules" / "stats" / "contracts.py", _DROP_RECORD, "")
    code, output = add.run_generate(root)
    assert code == 1 and "SANDLOOM-T004" in output, output


def test_new_major_copies_a_released_contract_beside_the_old_one(
    tmp_path: Path,
) -> None:
    root = _provider_app(tmp_path)
    assert add.run_generate(root, "--release")[0] == 0
    code, output = add.run_generate(root, "--new-major", "stats.quota.v1")
    assert code == 0, output
    source = (root / "probe" / "modules" / "stats" / "contracts.py").read_text()
    assert '@contract("stats.quota.v1")' in source
    assert '@contract("stats.quota.v2")' in source
    assert "class QuotaV2:" in source and "class Quota:" in source
    snapshot = _snapshot(root, "stats", "contracts.snapshot.json")
    assert set(snapshot["contracts"]) == {"stats.quota.v1", "stats.quota.v2"}
    # v1 stays released and untouched; the copy is a draft.
    assert snapshot["released"] == {"stats.quota.v1": 1}
    # The next major exists: a second request is refused and writes nothing.
    code, output = add.run_generate(root, "--new-major", "stats.quota.v1")
    assert code == 2 and "stats.quota.v2 exists already" in output
    assert (root / "probe" / "modules" / "stats" / "contracts.py").read_text() == source


def test_new_major_copies_a_released_event(tmp_path: Path) -> None:
    root = _provider_app(tmp_path)
    assert add.run_generate(root, "--release")[0] == 0
    code, output = add.run_generate(root, "--new-major", "notes.note.archived.v1")
    assert code == 0, output
    events = (root / "probe" / "modules" / "notes" / "events.py").read_text()
    assert 'channel="notes.note.archived.v1"' in events
    assert 'channel="notes.note.archived.v2"' in events
    schemas = _snapshot(root, "notes", "module.snapshot.json")["events"]
    assert {"notes.note.archived.v1", "notes.note.archived.v2"} <= set(schemas)


def test_new_major_refuses_a_draft_an_unknown_name_and_a_check_run(
    tmp_path: Path,
) -> None:
    root = _provider_app(tmp_path)
    contracts = root / "probe" / "modules" / "stats" / "contracts.py"
    before = contracts.read_text()
    code, output = add.run_generate(root, "--new-major", "stats.quota.v1")
    assert code == 2 and "is a draft" in output, output
    assert add.run_generate(root, "--release")[0] == 0
    code, output = add.run_generate(root, "--new-major", "stats.ghost.v1")
    assert code == 2 and "has no contract or event stats.ghost.v1" in output
    code, output = add.run_generate(root, "--new-major", "stats.quota")
    assert code == 2 and "not a versioned" in output
    code, output = add.run_generate(root, "--new-major", "stats.quota.v1", "--check")
    assert code == 2 and "drop --check" in output
    assert contracts.read_text() == before


def test_a_released_contract_stays_protected_when_its_snapshot_file_is_gone(
    tmp_path: Path,
) -> None:
    """A draft is explicit, never inferred from a missing file: the file written
    again records the current contract as released, so the next break is T004."""
    root = _provider_app(tmp_path)
    assert add.run_generate(root, "--release")[0] == 0
    (root / "probe" / "modules" / "stats" / "contracts.snapshot.json").unlink()
    code, output = add.run_generate(root)
    assert code == 0, output
    released = _snapshot(root, "stats", "contracts.snapshot.json")["released"]
    assert released == {"stats.quota.v1": 1}
    _edit(root / "probe" / "modules" / "stats" / "contracts.py", _DROP_RECORD, "")
    code, output = add.run_generate(root)
    assert code == 1 and "SANDLOOM-T004" in output, output


def test_a_released_event_stays_protected_when_its_snapshot_file_is_gone(
    tmp_path: Path,
) -> None:
    root = _provider_app(tmp_path)
    assert add.run_generate(root, "--release")[0] == 0
    (root / "probe" / "modules" / "notes" / "module.snapshot.json").unlink()
    code, output = add.run_generate(root)
    assert code == 0, output
    released = _snapshot(root, "notes", "module.snapshot.json")["released"]
    assert released == {"notes.note.archived.v1": 1, "notes.item.created.v1": 1}
    _edit(root / "probe" / "modules" / "notes" / "events.py", "    reason: str\n", "")
    code, output = add.run_generate(root)
    assert code == 1 and "SANDLOOM-T005" in output, output


def _drop_note_archived(root: Path) -> None:
    """Remove the ``NoteArchived`` class ``_provider_app`` appended last."""
    events = root / "probe" / "modules" / "notes" / "events.py"
    text = events.read_text(encoding="utf-8")
    kept = text.split("\n\nclass NoteArchived", 1)[0]
    assert kept != text
    events.write_text(kept.rstrip("\n") + "\n", encoding="utf-8")


def test_generate_removes_the_schema_of_an_event_no_module_declares_any_more(
    tmp_path: Path,
) -> None:
    root = _provider_app(tmp_path)
    schemas = root / "probe" / "shared" / "events"
    gone = schemas / "notes.note.archived.v1.json"
    kept = schemas / "notes.item.created.v1.json"
    gone_view = schemas / "notes_note_archived_v1.py"
    kept_view = schemas / "notes_item_created_v1.py"
    assert gone.is_file() and kept.is_file()
    assert gone_view.is_file() and kept_view.is_file()
    _drop_note_archived(root)
    code, output = add.run_generate(root, "--check")
    assert code == 1, output
    assert "notes.note.archived.v1.json" in output and "orphan" in output, output
    assert "notes_note_archived_v1.py" in output, output
    assert "notes.item.created.v1.json" not in output, output
    assert "notes_item_created_v1.py" not in output, output
    assert gone.is_file() and gone_view.is_file()  # --check never writes
    code, output = add.run_generate(root)
    assert code == 0, output
    assert "removed" in output and "notes.note.archived.v1.json" in output, output
    assert "notes_note_archived_v1.py" in output, output
    assert not gone.exists() and kept.is_file()
    assert not gone_view.exists() and kept_view.is_file()
    code, output = add.run_generate(root, "--check")
    assert code == 0, output


def test_generate_of_named_modules_leaves_an_event_schema_it_did_not_plan(
    tmp_path: Path,
) -> None:
    """A subset run plans only the named modules' files, so it cannot tell
    another module's schema from an orphan: only a whole run removes."""
    root = _provider_app(tmp_path)
    _drop_note_archived(root)
    gone = root / "probe" / "shared" / "events" / "notes.note.archived.v1.json"
    code, output = add.run_generate(root, "stats")
    assert code == 0, output
    assert gone.is_file()
    code, output = add.run_generate(root, "--check")
    assert code == 1 and "orphan" in output, output


def test_only_a_schema_of_a_composed_module_can_be_an_orphan(tmp_path: Path) -> None:
    """``notes`` is composed, so a channel it no longer declares is an orphan;
    ``billing`` is not, so nothing says its file is not still wanted."""
    root = _provider_app(tmp_path)
    schemas = root / "probe" / "shared" / "events"
    other = schemas / "billing.invoice.paid.v1.json"
    other.write_text("{}\n", encoding="utf-8")
    code, output = add.run_generate(root, "--check")
    assert code == 0, output
    renamed = schemas / "notes.note.renamed.v1.json"
    renamed.write_text("{}\n", encoding="utf-8")
    code, output = add.run_generate(root, "--check")
    assert code == 1 and "notes.note.renamed.v1.json" in output, output
    assert "billing" not in output, output
    code, output = add.run_generate(root)
    assert code == 0, output
    assert not renamed.exists() and other.is_file()


def test_a_json_file_that_is_no_channel_is_never_an_orphan(tmp_path: Path) -> None:
    """Only ``<channel>.json`` is a schema ``generate`` wrote: another JSON a
    team keeps in ``shared/events`` (named for a composed module or not) is
    neither deleted nor reported stale."""
    root = _provider_app(tmp_path)
    schemas = root / "probe" / "shared" / "events"
    kept = [
        schemas / "notes.json",
        schemas / "notes.draft.json",
        schemas / "notes.note.archived.json",  # no version segment
        schemas / "notes.note.arch-ived.v1.json",  # not a channel's characters
        schemas / "notes-note-archived.v1.json",
        schemas / "readme.json",
    ]
    for path in kept:
        path.write_text("{}\n", encoding="utf-8")
    code, output = add.run_generate(root, "--check")
    assert code == 0, output
    code, output = add.run_generate(root)
    assert code == 0, output
    assert all(path.is_file() for path in kept)


def test_event_channel_patterns_agree() -> None:
    """The orphan filter keeps its own copy of the channel pattern (the kernel
    does not import the SDK): pinned to the declaration's."""
    from sandloom.core.cli import generated
    from sandloom.sdk._decl import events

    assert generated._EVENT_CHANNEL.pattern == events._CHANNEL.pattern


def test_a_run_composing_a_subset_of_the_modules_leaves_the_others_schemas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``SANDLOOM_MODULES`` makes a process load fewer modules: the schemas of
    the ones it did not load are not orphans (``--check`` shows none)."""
    root = _provider_app(tmp_path)
    monkeypatch.setenv("SANDLOOM_MODULES", json.dumps(["probe.modules.stats"]))
    _, output = add.run_generate(root, "--check")
    assert "generated files" in output, output  # it ran: stale or up to date
    assert "orphan" not in output and "notes.note.archived" not in output, output
    assert (
        root / "probe" / "shared" / "events" / "notes.note.archived.v1.json"
    ).is_file()


def test_a_released_event_that_is_dropped_loses_its_mark_and_its_schema_file(
    tmp_path: Path,
) -> None:
    """The release marks let a name go (ADR-0017: it loses its mark), so the
    exported file goes with it, like the module snapshot's entry."""
    root = _provider_app(tmp_path)
    assert add.run_generate(root, "--release")[0] == 0
    _drop_note_archived(root)
    code, output = add.run_generate(root)
    assert code == 0, output
    released = _snapshot(root, "notes", "module.snapshot.json")["released"]
    assert "notes.note.archived.v1" not in released
    gone = root / "probe" / "shared" / "events" / "notes.note.archived.v1.json"
    assert not gone.exists()


def test_draft_writes_a_named_entry_as_a_draft_in_a_fresh_file(
    tmp_path: Path,
) -> None:
    root = _provider_app(tmp_path)
    assert add.run_generate(root, "--release")[0] == 0
    (root / "probe" / "modules" / "stats" / "contracts.snapshot.json").unlink()
    code, output = add.run_generate(root, "--draft", "stats.quota.v1")
    assert code == 0, output
    assert _snapshot(root, "stats", "contracts.snapshot.json")["released"] == {}
    # A draft changes freely, as before.
    _edit(root / "probe" / "modules" / "stats" / "contracts.py", _DROP_RECORD, "")
    assert add.run_generate(root)[0] == 0


def test_draft_refuses_a_released_entry_and_an_unknown_name_and_a_check_run(
    tmp_path: Path,
) -> None:
    root = _provider_app(tmp_path)
    assert add.run_generate(root, "--release")[0] == 0
    snapshot = root / "probe" / "modules" / "stats" / "contracts.snapshot.json"
    before = snapshot.read_text()
    code, output = add.run_generate(root, "--draft", "stats.quota.v1")
    assert code != 0 and "stats.quota.v1 is released" in output, output
    code, output = add.run_generate(root, "--draft", "stats.ghost.v1")
    assert code == 2 and "names no module, contract or event" in output, output
    assert "stats.ghost.v1" in output
    code, output = add.run_generate(root, "--draft", "stats.quota.v1", "--check")
    assert code == 2 and "drop --check" in output, output
    assert snapshot.read_text() == before


def test_new_major_after_a_refused_break_says_where_the_copy_went(
    tmp_path: Path,
) -> None:
    """The T004 hint names `--new-major`; run against a tree whose contract is
    already broken it copies the broken declaration, and says that the generated
    files wait until the old major is restored."""
    root = _provider_app(tmp_path)
    assert add.run_generate(root, "--release")[0] == 0
    contracts = root / "probe" / "modules" / "stats" / "contracts.py"
    _edit(contracts, _DROP_RECORD, "")
    assert add.run_generate(root)[0] == 1
    code, output = add.run_generate(root, "--new-major", "stats.quota.v1")
    assert code != 0 and "stats.quota.v2" in output, output
    assert "restored as released" in output, output


def test_a_module_that_imports_only_the_dto_copies_gets_them_written(
    tmp_path: Path,
) -> None:
    """A module imports ``<module>_dto`` before any generate wrote it: the DTO
    copies are planned from the provider, not refused as an unknown stem."""
    root, where = _app_with_provider(tmp_path)
    add.add_module("reports", where)
    shared = root / "probe" / "shared" / "contracts"
    dto = next(shared.glob("stats*_dto.py"))
    dto.unlink()
    init = root / "probe" / "modules" / "reports" / "__init__.py"
    init.write_text(
        f"from probe.shared.contracts.{dto.stem} import *  # noqa: F401,F403\n"
        + init.read_text(),
        encoding="utf-8",
    )
    code, output = add.run_generate(root)
    assert code == 0, output
    assert dto.is_file()


def test_two_modules_importing_each_others_stubs_are_told_why(
    tmp_path: Path,
) -> None:
    """Neither provider imports until the other's stub exists: the refusal names
    that, not only "no importable provider"."""
    root = _app(tmp_path, everything=False)
    where = add.layout(root)
    add.add_module("alpha", where)
    add.add_module("beta", where)
    add.add_contract("alpha", "one", where)
    add.add_contract("beta", "two", where)
    code, output = add.run_generate(root, *add.draft_options(add.own_modules(root)))
    assert code == 0, output
    shared = root / "probe" / "shared" / "contracts"
    for module, other in (("alpha", "beta_two_v1"), ("beta", "alpha_one_v1")):
        path = root / "probe" / "modules" / module / "contracts.py"
        path.write_text(
            f"from probe.shared.contracts.{other} import *  # noqa: F401,F403\n"
            + path.read_text(),
            encoding="utf-8",
        )
        (shared / f"{other}.py").unlink()
    code, output = add.run_generate(root)
    assert code != 0
    assert "wait on each other" in output, output
