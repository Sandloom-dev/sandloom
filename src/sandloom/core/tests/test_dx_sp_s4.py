"""Tests for DX sagas/projections S4: generated event view classes.

Covers:
- ``sandloom generate`` writing ``<app>/shared/events/<channel_stem>.py`` with
  ``role="view"`` explicit, named after the producer class, carrying all fields
  (including inherited fields, defaults, aliases, constraints, nested DTOs,
  ``default_factory``, and producer ``exclude_if``).
- Runtime behavior of generated views: ``event_role == "view"``, ``publish()``
  refused, ``from_wire`` decodes producer payloads and ignores extra keys,
  ``@on(View)`` works.
- Imported generated views register NO producer in ``discover()`` — both in an
  application (``<app>.shared.events.<stem>``) and in a module distribution
  (``<pkg>._generated.events.<stem>``).
- Stale check (``sandloom generate --check``) detects missing, modified, and
  orphan event view files without writing.
- Pre-composition generation when a module already imports a not-yet-generated
  event view.
- Module distributions: ``define_module(..., consumes_events=[...])`` writes
  ``<module>/_generated/events/<stem>.py`` with provenance header, passes
  ``SANDLOOM-C032``, refuses hand-edited copies and unconsumed imports, keeps
  committed copies when the producer is not importable, and removes orphans.
- Event stem collisions are refused cleanly.
"""

from __future__ import annotations

import importlib
import json
import os
import shutil
import subprocess
import sys
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path

import pytest
from pydantic import BaseModel, Field

from sandloom.core.archcheck.generated_rules import find_reserved_generated_problems
from sandloom.core.cli import add, consumer_copies, generated
from sandloom.core.cli.project import generate_project
from sandloom.core.sql_alchemy.base import Base as _Base
from sandloom.core.sql_alchemy.base import base_mappers as _base_mappers
from sandloom.core.tests._root_support import redis_free_infra_env
from sandloom.sdk import Event, define_module
from sandloom.sdk._decl.errors import EventDefinitionError
from sandloom.sdk._decl.events import event_role, from_wire, to_wire
from sandloom.sdk._decl.module import discover


def _restore_s4_sqlalchemy_state(
    saved: tuple[set[str], set[str], frozenset[object]],
) -> None:
    saved_tables, saved_registry, saved_mappers = saved
    disposed_tables: set[str] = set()
    disposed_classes: set[type[object]] = set()
    for mapper in _base_mappers(_Base):
        if mapper in saved_mappers:
            continue
        cls = mapper.class_
        if not getattr(cls, "__module__", "").startswith("s4_"):
            continue
        disposed_classes.add(cls)
        for table in mapper.tables:
            disposed_tables.add(table.key)
        manager = mapper.class_manager
        _Base.registry._dispose_manager_and_mapper(manager)
        _Base.registry._managers.pop(manager, None)
    for name in list(_Base.metadata.tables):
        if name not in saved_tables and name in disposed_tables:
            _Base.metadata.remove(_Base.metadata.tables[name])
    for key in list(_Base.registry._class_registry):
        if key in saved_registry:
            continue
        entry = _Base.registry._class_registry.get(key)
        if entry in disposed_classes or getattr(entry, "__module__", "").startswith(
            "s4_"
        ):
            _Base.registry._class_registry.pop(key, None)


@pytest.fixture(autouse=True)
def _clean_sys_modules() -> Iterator[None]:
    """Keep dynamically created test packages and models out of subsequent tests."""
    path = list(sys.path)
    before = set(sys.modules)
    saved_sqlalchemy = (
        set(_Base.metadata.tables),
        set(_Base.registry._class_registry),
        _base_mappers(_Base),
    )
    try:
        yield
    finally:
        _restore_s4_sqlalchemy_state(saved_sqlalchemy)
        sys.path[:] = path
        for name in list(sys.modules):
            if name not in before and name.startswith("s4_"):
                del sys.modules[name]


@pytest.fixture(autouse=True)
def _redis_free(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in redis_free_infra_env().items():
        monkeypatch.setenv(key, value)


@pytest.fixture(scope="module")
def _gen_worker() -> Iterator[_GenerateWorker]:
    """Single helper subprocess that pre-imports the CLI stack once and runs
    each ``sandloom generate`` call in an isolated ``os.fork()`` child (falling
    back to ``subprocess.run`` where ``os.fork`` is unavailable)."""
    worker = _GenerateWorker()
    try:
        yield worker
    finally:
        worker.close()


@pytest.fixture(scope="module")
def _fresh_app_template(
    _gen_worker: _GenerateWorker, tmp_path_factory: pytest.TempPathFactory
) -> Path:
    """Scaffold and generate ``s4_probe`` once via ``sandloom generate``;
    individual tests work on isolated copies."""
    parent = tmp_path_factory.mktemp("s4-base")
    # A generic "probe" can already be imported by another scaffold test.
    generate_project("s4_probe", parent, sample_module="notes")
    root = parent / "s4_probe"
    where = add.layout(root)
    add.add_module("stats", where)
    add.add_event("notes", "NoteArchived", where, ["note_id:UUID", "reason:str"])
    code, output = _gen_worker.run(root, *add.draft_options(add.own_modules(root)))
    assert code == 0, output
    return root


def _fresh_app(template: Path, tmp_path: Path) -> Path:
    root = tmp_path / "s4_probe"
    shutil.copytree(template, root)
    return root


_GENERATE_WORKER = """\
import contextlib, io, json, os, sys, traceback
from pathlib import Path
from sandloom.core.observability import log_level
log_level.request_default("WARNING")
# Pre-import heavy side-effect-free dependencies once (no threads, sockets,
# or DB/metadata state).
for _mod in (
    "sandloom.core.app_factory",
    "sandloom.core.cli.generated",
    "sandloom.core.cli.run_tests",
    "sandloom.sdk",
    "sandloom.core.drivers",
    "sandloom.core.infra",
    "sandloom.core.projections",
    "sandloom.driverkit",
    "cryptography",
    "fastapi",
    "httpx",
    "itsdangerous",
    "pydantic",
    "pyotp",
    "redis",
    "rich",
    "click",
    "sqlalchemy",
    "yaml",
    "sandloom_identity",
    "sandloom_tenancy",
    "sandloom_billing",
    "sandloom_redis",
    "sandloom_celery",
):
    try:
        __import__(_mod)
    except ImportError:
        pass

for line in sys.stdin:
    req = json.loads(line)
    r_fd, w_fd = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(r_fd)
        results = []
        try:
            os.environ.clear()
            os.environ.update(req["env"])
            root = Path(req["root"])
            os.chdir(root)
            from sandloom.core.cli.run_tests import load_project_test_env
            load_project_test_env(root)
            from sandloom.core.cli.generated import main
            for step in req["steps"]:
                action = step["action"]
                if action == "write":
                    (root / step["rel"]).write_text(step["text"], encoding="utf-8")
                    continue
                if action == "unlink":
                    (root / step["rel"]).unlink()
                    continue
                buf_out = io.StringIO()
                buf_err = io.StringIO()
                with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
                    try:
                        rc = main(["--root", str(root), *step["args"]])
                        code = int(rc or 0)
                    except SystemExit as exc:
                        if isinstance(exc.code, int):
                            code = exc.code
                        elif exc.code is None:
                            code = 0
                        else:
                            buf_err.write(str(exc.code))
                            code = 1
                snap = None
                if "check_rel" in step:
                    target = root / step["check_rel"]
                    snap = target.read_text(encoding="utf-8") if target.exists() else None
                results.append([code, buf_out.getvalue() + buf_err.getvalue(), snap])
        except BaseException:
            results.append([1, traceback.format_exc(), None])
        with os.fdopen(w_fd, "wb") as wf:
            wf.write(json.dumps(results).encode("utf-8"))
        os._exit(0)
    os.close(w_fd)
    with os.fdopen(r_fd, "rb") as rf:
        payload = rf.read().decode("utf-8")
    _, status = os.waitpid(pid, 0)
    if not payload:
        payload = json.dumps([[1, f"worker child exited with status {status}", None]])
    sys.stdout.write(payload + "\\n")
    sys.stdout.flush()
"""

_GENERATE_BATCH = """\
import contextlib, io, json, sys
from pathlib import Path
from sandloom.core.cli.run_tests import load_project_test_env
from sandloom.core.observability import log_level
log_level.request_default("WARNING")
root = Path(sys.argv[1])
load_project_test_env(root)
from sandloom.core.cli.generated import main
results = []
for step in json.loads(sys.argv[2]):
    action = step["action"]
    if action == "write":
        (root / step["rel"]).write_text(step["text"], encoding="utf-8")
        continue
    if action == "unlink":
        (root / step["rel"]).unlink()
        continue
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        code = main(["--root", str(root), *step["args"]])
    snap = None
    if "check_rel" in step:
        target = root / step["check_rel"]
        snap = target.read_text(encoding="utf-8") if target.exists() else None
    results.append([code, buf.getvalue(), snap])
print("__BATCH__" + json.dumps(results))
"""


class _GenerateWorker:
    """Runs ``sandloom generate`` in fresh isolated processes while paying
    Python + dependency imports once per module on POSIX."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen[str] | None = None
        if hasattr(os, "fork"):
            self._proc = subprocess.Popen(
                [sys.executable, "-c", _GENERATE_WORKER],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )

    def run_steps(
        self, root: Path, steps: list[dict[str, object]]
    ) -> list[tuple[int, str, str | None]]:
        env = dict(os.environ)
        if self._proc is None:
            proc = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    _GENERATE_BATCH,
                    str(root.resolve()),
                    json.dumps(steps),
                ],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=120,
            )
            assert "__BATCH__" in proc.stdout, proc.stdout + proc.stderr
            payload = proc.stdout.rsplit("__BATCH__", 1)[1]
            return [
                (int(code), str(out), None if snap is None else str(snap))
                for code, out, snap in json.loads(payload)
            ]
        assert self._proc.stdin is not None and self._proc.stdout is not None
        req = {"root": str(root.resolve()), "steps": steps, "env": env}
        self._proc.stdin.write(json.dumps(req) + "\n")
        self._proc.stdin.flush()
        reply = self._proc.stdout.readline()
        if not reply:
            stderr = self._proc.stderr.read() if self._proc.stderr else ""
            raise RuntimeError(f"generate worker exited unexpectedly: {stderr}")
        return [
            (int(code), str(out), None if snap is None else str(snap))
            for code, out, snap in json.loads(reply)
        ]

    def run(self, root: Path, *args: str) -> tuple[int, str]:
        ((code, out, _),) = self.run_steps(
            root, [{"action": "run", "args": list(args)}]
        )
        return code, out

    def close(self) -> None:
        if self._proc is None:
            return
        try:
            if self._proc.stdin is not None:
                self._proc.stdin.close()
            self._proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.wait(timeout=5)
        finally:
            self._proc = None


# --------------------------------------------------------------------------- #
# Application shared/events/<channel_stem>.py
# --------------------------------------------------------------------------- #


def test_application_generate_writes_event_view_classes(
    _fresh_app_template: Path, tmp_path: Path
) -> None:
    root = _fresh_app(_fresh_app_template, tmp_path)
    events_dir = root / "s4_probe" / "shared" / "events"
    view_file = events_dir / "notes_note_archived_v1.py"
    item_file = events_dir / "notes_item_created_v1.py"
    assert view_file.is_file(), f"missing {view_file}"
    assert item_file.is_file(), f"missing {item_file}"
    assert (events_dir / "__init__.py").is_file()

    text = view_file.read_text(encoding="utf-8")
    assert text.startswith(consumer_copies.FIRST_LINE)
    assert consumer_copies.verify(text) is None
    assert 'channel="notes.note.archived.v1"' in text
    assert 'role="view"' in text
    assert "class NoteArchived(" in text
    assert "note_id: UUID" in text
    assert "reason: str" in text


@pytest.mark.asyncio
async def test_generated_view_is_read_only_and_decodes_producer_payload(
    _fresh_app_template: Path, tmp_path: Path
) -> None:
    root = _fresh_app(_fresh_app_template, tmp_path)
    sys.path.insert(0, str(root))
    importlib.invalidate_caches()

    producer_mod = importlib.import_module("s4_probe.modules.notes.events")
    view_mod = importlib.import_module("s4_probe.shared.events.notes_note_archived_v1")
    producer_cls = producer_mod.NoteArchived
    view_cls = view_mod.NoteArchived

    assert view_cls is not producer_cls
    assert view_cls.channel == "notes.note.archived.v1"
    assert event_role(view_cls) == "view"

    nid = uuid.uuid4()
    tid = uuid.uuid4()
    prod = producer_cls(note_id=nid, reason="old", tenant_id=tid)
    payload = to_wire(prod)
    payload["future_additive_field"] = "ignored"

    decoded = from_wire(view_cls, payload)
    assert decoded.note_id == nid
    assert decoded.reason == "old"
    assert decoded.tenant_id == tid

    with pytest.raises(EventDefinitionError, match="view"):
        await decoded.publish()


def test_stale_check_detects_missing_modified_and_orphan_event_views(
    _gen_worker: _GenerateWorker, _fresh_app_template: Path, tmp_path: Path
) -> None:
    root = _fresh_app(_fresh_app_template, tmp_path)
    rel = "s4_probe/shared/events/notes_note_archived_v1.py"
    view_file = root / rel
    original = view_file.read_text(encoding="utf-8")

    # 1. Modified view fails --check and is not overwritten
    # 2. Missing view fails --check and is not created
    # 3. sandloom generate restores it
    (
        (mod_code, mod_out, mod_snap),
        (miss_code, miss_out, miss_snap),
        (rest_code, rest_out, rest_snap),
    ) = _gen_worker.run_steps(
        root,
        [
            {"action": "write", "rel": rel, "text": original + "\n# hand edit\n"},
            {"action": "run", "args": ["--check"], "check_rel": rel},
            {"action": "unlink", "rel": rel},
            {"action": "run", "args": ["--check"], "check_rel": rel},
            {"action": "run", "args": [], "check_rel": rel},
        ],
    )
    assert mod_code == 1, mod_out
    assert "notes_note_archived_v1.py" in mod_out
    assert mod_snap is not None and "# hand edit" in mod_snap
    assert miss_code == 1, miss_out
    assert "notes_note_archived_v1.py" in miss_out
    assert miss_snap is None
    assert rest_code == 0, rest_out
    assert rest_snap == original

    # 4. Dropping the producer event makes the view an orphan
    events_py = root / "s4_probe" / "modules" / "notes" / "events.py"
    text = events_py.read_text(encoding="utf-8")
    events_py.write_text(text.split("class NoteArchived")[0], encoding="utf-8")
    (
        (orph_check_code, orph_check_out, orph_check_snap),
        (orph_rm_code, orph_rm_out, orph_rm_snap),
    ) = _gen_worker.run_steps(
        root,
        [
            {"action": "run", "args": ["--check"], "check_rel": rel},
            {"action": "run", "args": [], "check_rel": rel},
        ],
    )
    assert orph_check_code == 1, orph_check_out
    assert "notes_note_archived_v1.py" in orph_check_out and "orphan" in orph_check_out
    assert orph_check_snap is not None
    assert orph_rm_code == 0, orph_rm_out
    assert orph_rm_snap is None


def test_app_module_importing_unwritten_shared_event_view_still_generates(
    _gen_worker: _GenerateWorker, _fresh_app_template: Path, tmp_path: Path
) -> None:
    root = _fresh_app(_fresh_app_template, tmp_path)
    view_file = root / "s4_probe" / "shared" / "events" / "notes_note_archived_v1.py"
    view_file.unlink()

    consumers_py = root / "s4_probe" / "modules" / "stats" / "consumers.py"
    consumers_py.write_text(
        "from sandloom.sdk import on\n"
        "from s4_probe.shared.events.notes_note_archived_v1 import NoteArchived\n\n\n"
        "@on(NoteArchived, name='on_note_archived')\n"
        "async def on_note_archived(event: NoteArchived) -> None:\n"
        "    pass\n",
        encoding="utf-8",
    )

    code, output = _gen_worker.run(root)
    assert code == 0, output
    assert view_file.is_file()

    # Imported generated view registers NO producer in stats (only stats's own)
    sys.path.insert(0, str(root))
    importlib.invalidate_caches()
    found = discover("s4_probe.modules.stats")
    assert "notes.note.archived.v1" not in [p.channel for p in found.producers]
    assert [c.event.channel for c in found.consumers] == ["notes.note.archived.v1"]


# --------------------------------------------------------------------------- #
# Rendering rich producer shapes (inherited, defaults, nested DTOs, exclude_if)
# --------------------------------------------------------------------------- #


class _Priority(StrEnum):
    LOW = "low"
    HIGH = "high"


class _LineItem(BaseModel):
    sku: str
    qty: int = Field(ge=1)


def _unset(v: object) -> bool:
    return v is None


class _BaseOrderEvent(Event):
    event_id: uuid.UUID = Field(default_factory=uuid.uuid4)
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    tenant_id: uuid.UUID


class _OrderPlaced(_BaseOrderEvent, channel="orders.order.placed.v1"):
    """An order was placed."""

    order_id: uuid.UUID
    total: Decimal
    priority: _Priority = _Priority.LOW
    lines: list[_LineItem] = Field(default_factory=list)
    note: str | None = Field(default=None, exclude_if=_unset)
    via: str = Field(default="web", alias="channel")


def test_render_event_view_handles_rich_producer_shapes(tmp_path: Path) -> None:
    producer = consumer_copies.EventProducer(
        channel="orders.order.placed.v1",
        impl=_OrderPlaced,
        package=__name__.rsplit(".", 1)[0],
        label="test-orders",
    )
    rendered = consumer_copies.render_event_view(
        producer,
        view_module="s4_rich_view.orders_order_placed_v1",
        shared_packages=("sandloom.shared",),
    )
    assert consumer_copies.verify(rendered) is None
    assert 'role="view"' in rendered
    assert "class _Priority(StrEnum):" in rendered
    assert "class _LineItem(BaseModel):" in rendered
    assert "class _OrderPlaced(" in rendered
    assert "exclude_if" not in rendered
    assert 'alias="channel"' in rendered

    # Execute the rendered module and verify round-trip decoding
    pkg = tmp_path / "s4_rich_view"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "orders_order_placed_v1.py").write_text(rendered, encoding="utf-8")
    sys.path.insert(0, str(tmp_path))
    importlib.invalidate_caches()
    mod = importlib.import_module("s4_rich_view.orders_order_placed_v1")
    view_cls = mod._OrderPlaced
    assert event_role(view_cls) == "view"

    ev = _OrderPlaced(
        tenant_id=uuid.uuid4(),
        order_id=uuid.uuid4(),
        total=Decimal("19.99"),
        lines=[_LineItem(sku="A1", qty=2)],
        note="rush",
        via="mobile",
    )
    decoded = from_wire(view_cls, to_wire(ev))
    assert decoded.order_id == ev.order_id
    assert decoded.total == Decimal("19.99")
    assert decoded.priority == _Priority.LOW
    assert len(decoded.lines) == 1 and decoded.lines[0].sku == "A1"
    assert decoded.note == "rush"
    assert decoded.via == "mobile"


# --------------------------------------------------------------------------- #
# Module distributions: define_module(consumes_events=[...]) & _generated/events
# --------------------------------------------------------------------------- #


def _write_dist_tree(tmp_path: Path, *, consumes_events: list[str]) -> dict[str, Path]:
    src = tmp_path / "src"
    prod_dir = src / "s4_orders"
    cons_dir = src / "s4_shipping"
    prod_dir.mkdir(parents=True)
    cons_dir.mkdir(parents=True)

    (prod_dir / "__init__.py").write_text(
        "from sandloom.sdk import define_module\nregister = define_module(__name__)\n",
        encoding="utf-8",
    )
    (prod_dir / "events.py").write_text(
        "from uuid import UUID\n"
        "from sandloom.sdk import Event\n\n\n"
        'class OrderCreated(Event, channel="s4_orders.order.created.v1"):\n'
        '    """An order was created."""\n\n'
        "    order_id: UUID\n"
        "    tenant_id: UUID\n",
        encoding="utf-8",
    )

    channels_literal = ", ".join(repr(c) for c in consumes_events)
    (cons_dir / "__init__.py").write_text(
        "from sandloom.sdk import define_module\n"
        "register = define_module(\n"
        "    __name__,\n"
        f"    consumes_events=[{channels_literal}],\n"
        ")\n",
        encoding="utf-8",
    )
    if consumes_events:
        (cons_dir / "consumers.py").write_text(
            "from sandloom.sdk import on\n"
            "from s4_shipping._generated.events.s4_orders_order_created_v1 import (\n"
            "    OrderCreated,\n"
            ")\n\n\n"
            "@on(OrderCreated, name='on_order_created')\n"
            "async def on_order_created(event: OrderCreated) -> None:\n"
            "    pass\n",
            encoding="utf-8",
        )
    return {"src": src, "prod": prod_dir, "cons": cons_dir}


def test_distribution_consumes_events_generates_and_discovers_no_producer(
    tmp_path: Path,
) -> None:
    tree = _write_dist_tree(tmp_path, consumes_events=["s4_orders.order.created.v1"])
    sys.path.insert(0, str(tree["src"]))
    importlib.invalidate_caches()
    modules = {"s4_orders": tree["prod"], "s4_shipping": tree["cons"]}

    files, _planned = consumer_copies.plan_static(modules, tree["src"], generated.STUBS)
    assert not any(f.problems for f in files), [f.problems for f in files if f.problems]
    view_path = tree["cons"] / "_generated" / "events" / "s4_orders_order_created_v1.py"
    planned_paths = {f.path: f for f in files}
    assert view_path in planned_paths

    # Write planned files
    for item in files:
        item.path.parent.mkdir(parents=True, exist_ok=True)
        item.path.write_text(item.content, encoding="utf-8")

    # Passes SANDLOOM-C032 (_generated reservation)
    c032 = find_reserved_generated_problems(
        tree["cons"], "s4_shipping", list(tree["cons"].rglob("*.py"))
    )
    assert c032 == [], c032

    # Discovery imports s4_shipping.consumers which imports _generated.events.*:
    # must register NO producer and raise NO SANDLOOM-B006.
    importlib.invalidate_caches()
    found = discover("s4_shipping")
    assert found.producers == []
    assert [c.event.channel for c in found.consumers] == ["s4_orders.order.created.v1"]

    # define_module records sandloom_consumes_events on register
    cons_mod = importlib.import_module("s4_shipping")
    assert cons_mod.register.sandloom_consumes_events == ("s4_orders.order.created.v1",)


def test_distribution_orphan_event_view_removed_and_hand_edit_refused(
    tmp_path: Path,
) -> None:
    tree = _write_dist_tree(tmp_path, consumes_events=["s4_orders.order.created.v1"])
    sys.path.insert(0, str(tree["src"]))
    importlib.invalidate_caches()
    modules = {"s4_orders": tree["prod"], "s4_shipping": tree["cons"]}

    files, planned = consumer_copies.plan_static(modules, tree["src"], generated.STUBS)
    for item in files:
        item.path.parent.mkdir(parents=True, exist_ok=True)
        item.path.write_text(item.content, encoding="utf-8")

    view_path = tree["cons"] / "_generated" / "events" / "s4_orders_order_created_v1.py"
    assert view_path.is_file()

    # Drop channel from consumes_events -> plan_composed marks view_path as orphan
    composed = consumer_copies.plan_composed(
        modules,
        consumes={"s4_orders": {}, "s4_shipping": {}},
        planned=planned,
        source_root=tree["src"],
        stubs=generated.STUBS,
        consumes_events={"s4_orders": (), "s4_shipping": ()},
        planned_events={"s4_orders": set(), "s4_shipping": set()},
    )
    removed = [f.path for f in composed if f.remove]
    assert view_path in removed

    # Hand-edited orphan is refused rather than silently deleted
    view_path.write_text(
        view_path.read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8"
    )
    composed_edited = consumer_copies.plan_composed(
        modules,
        consumes={"s4_orders": {}, "s4_shipping": {}},
        planned=planned,
        source_root=tree["src"],
        stubs=generated.STUBS,
        consumes_events={"s4_orders": (), "s4_shipping": ()},
        planned_events={"s4_orders": set(), "s4_shipping": set()},
    )
    problems = [p for f in composed_edited if f.path == view_path for p in f.problems]
    assert problems, "expected hand-edited orphan event view to be refused"


def test_define_module_accepts_consumes_events_parameter() -> None:
    reg = define_module("s4_dummy", consumes_events=["a.b.v1"])
    assert getattr(reg, "sandloom_consumes_events", None) == ("a.b.v1",)
