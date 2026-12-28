"""``sandloom add`` and the 1.0 templates — core generators (spec §5.9, §9.1;
ledger C-GEN-01..07, G-MIGRATE-12).

Covers ``add module``, ``add task``, ``add event``, ``add consumer``,
``--no-tenant``, ``add --help``, ``migrate drift``, and the full generated
app's own test suite. Sibling files hold contracts/beginner-tier/static-gates
(``test_sdk_generators_contracts.py``), release marks
(``test_sdk_generators_releases.py``), and event schemas/orphans
(``test_sdk_generators_events.py``).
"""

from __future__ import annotations

import ast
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

from sandloom.core.archcheck.manifest import load_rules
from sandloom.core.archcheck.runner import run_checks
from sandloom.core.cli import add
from sandloom.core.tests._root_support import redis_free_infra_env
from tests.sdk._generators_helpers import (
    BACKEND,
    app,
    isolate_probe_app,
    provider_app,
    run,
    run_generate,
    set_redis_free_infra_env,
    snapshot,
)


@pytest.fixture(autouse=True)
def _leave_no_probe_app_imported() -> Iterator[None]:
    with isolate_probe_app():
        yield


@pytest.fixture(autouse=True)
def _generated_app_children_run_without_redis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_redis_free_infra_env(monkeypatch)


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


def test_add_module_writes_only_inside_the_package(tmp_path: Path) -> None:
    root = app(tmp_path, everything=False)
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
    root = app(tmp_path, everything=False)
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
    root = app(tmp_path, everything=False)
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
    root = app(tmp_path, everything=False)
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
    root = app(tmp_path, everything=False)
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
    root = app(tmp_path, everything=False)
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
    reference = app(plain, everything=False, fresh=True)
    _cli(reference, "module", "board")
    _cli(reference, "event", "notes", "NoteShared")
    says = tmp_path / "says"
    says.mkdir()
    root = app(says, everything=False, fresh=True)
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
    root = app(tmp_path, everything=False, fresh=True)
    files = _files(root / "probe" / "modules" / "notes")
    assert "class NotesItem(TenantScoped, Base):" in files["models/item.py"]
    assert "tenant_id" in files["events.py"]


def test_the_tenant_scoped_tests_bind_the_tenant_the_apps_mode_expects(
    tmp_path: Path,
) -> None:
    """The sample module's tests pass in an app run with ``TENANCY_MODE=single``
    (the one canonical tenant; any other is 403 ``tenant_mismatch``) as in a
    multi-tenant one, from one scaffold that reads no setting. The helper picks
    the tenant at run time, from the app's own settings; both tests use it, and
    the isolation test asserts the 403 where there is one tenant."""
    from types import SimpleNamespace

    root = app(tmp_path, everything=False)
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
    root = app(tmp_path, everything=False)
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
    root = app(tmp_path, everything=False)
    _cli(root, "module", "board")
    files = _files(root / "probe" / "modules" / "board")
    assert "class BoardItem(TenantScoped, Base):" in files["models/item.py"]
    assert "tenant_id" in files["events.py"]
    assert "enable_tenant_rls" in "".join(files.values())


def test_add_event_with_no_tenant_adds_no_tenant_id(tmp_path: Path) -> None:
    """The default field list is the entity id alone; a ``tenant_id`` you name
    yourself is still written (a tenant-less event is legal, so is one that
    carries a tenant)."""
    root = app(tmp_path, everything=False)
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
    root = app(tmp_path, everything=False)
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
    root = app(tmp_path, everything=False)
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
    root = app(tmp_path, everything=False)
    assert add.main(["--root", str(root), "module", "board", "--no-tenant"]) == 0
    assert (
        add.main(["--root", str(root), "event", "board", "ItemArchived", "--no-tenant"])
        == 0
    )
    exported = root / "probe" / "shared" / "events" / "board.item.archived.v1.json"
    schema = json.loads(exported.read_text(encoding="utf-8"))
    assert list(schema["properties"]) == ["item_id"]
    code, output = run_generate(root, "--check")
    assert code == 0, output


def test_sandloom_add_module_takes_entity_empty_and_settings(tmp_path: Path) -> None:
    """The command line reaches ``add_module``: ``--entity`` names the example,
    ``--empty`` leaves it out, ``--settings`` writes ``settings.py``; the result
    generates and checks clean."""
    root = app(tmp_path, everything=False)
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
    code, output = run_generate(root, "--check")
    assert code == 0, output


def test_add_consumer_takes_the_producer_schema_or_marks_unverified(
    tmp_path: Path,
) -> None:
    root = app(tmp_path, everything=False)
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
    root = app(tmp_path, everything=False)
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
        timeout=60,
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
    root = app(tmp_path)
    code, output = run_generate(root)
    assert code == 0, output
    assert "C025" not in output  # a view that matches says nothing
    consumers = root / "probe" / "modules" / "stats" / "consumers.py"
    source = consumers.read_text()
    assert "    tenant_id: UUID\n" in source
    consumers.write_text(
        source.replace("    tenant_id: UUID\n", "    tenant_id: UUID\n    ghost: str\n")
    )
    code, output = run_generate(root)
    assert code == 0, output  # a warning, never a failure
    assert "warning:" in output and "SANDLOOM-C025" in output, output
    assert "ghost" in output and "stats/consumers.py" in output, output
    code, output = run_generate(root, "--check")
    assert "C025" not in output  # --check writes nothing and leaves it to the check
    rules = load_rules(root / "architecture_rules.yml")
    failing = run_checks(rules, only=["event-view-compat"])
    assert [v.code for v in failing] == ["SANDLOOM-C025"]  # the check does fail


def test_an_existing_target_is_never_overwritten(tmp_path: Path) -> None:
    root = app(tmp_path, everything=False)
    where = add.layout(root)
    sagas = root / "probe" / "modules" / "notes" / "sagas.py"
    sagas.write_text("# hand-written\n")
    created = add.add_saga("notes", "reserve", where)
    assert sagas.read_text() == "# hand-written\n"
    assert sagas.with_name("sagas.py.new") in created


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
        root = app(tmp_path)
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
        run(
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
    root = app(tmp_path, everything=False)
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
    assert "migration drift: none (1 module chain(s)" in run(drift, root, env)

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


def test_a_new_project_starts_as_drafts(tmp_path: Path) -> None:
    root = provider_app(tmp_path)
    assert snapshot(root, "stats", "contracts.snapshot.json")["released"] == {}
    assert snapshot(root, "notes", "module.snapshot.json")["released"] == {}
    exported = root / "probe" / "shared" / "events" / "notes.note.archived.v1.json"
    assert json.loads(exported.read_text(encoding="utf-8"))["x-sandloom-released"] == 0
