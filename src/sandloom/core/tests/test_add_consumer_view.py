"""``sandloom add consumer``: the view keeps the channel's required fields, so the
scaffolded test hands ``deliver`` a payload the producer's schema accepts, whether
``add event`` or ``add consumer`` ran first.

The check is the one ``deliver`` makes (SANDLOOM-R004): the payload of the event the
generated test builds is validated against ``<app>/shared/events/<channel>.json``.
"""

from __future__ import annotations

import ast
import asyncio
import atexit
import contextlib
import importlib
import io
import json
import os
import shutil
import sys
import tempfile
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from dotenv import load_dotenv

import sandloom.core.config.module_settings as _module_settings
import sandloom.core.config.settings as _settings_mod
import sandloom.core.descriptors.module_names as _module_names
import sandloom.core.infra.config as _infra_config
import sandloom.core.loader.plugin_loader as _plugin_loader
from sandloom.core.cli import add, generated
from sandloom.core.cli.add import cli as add_cli
from sandloom.core.cli.project import generate_project
from sandloom.core.observability import log_level as _log_level
from sandloom.core.sql_alchemy.base import Base as _Base
from sandloom.core.sql_alchemy.base import base_mappers as _base_mappers
from sandloom.core.testing.connections import apply_test_pool_profile
from sandloom.core.testing.workers import apply_test_overrides
from sandloom.core.tests._root_support import redis_free_infra_env

CHANNEL = "contacts.contact.created.v1"

_TEMPLATE_ROOT = Path(tempfile.mkdtemp(prefix="sandloom-consumer-view-tpl-"))
atexit.register(shutil.rmtree, _TEMPLATE_ROOT, True)
_TEMPLATES: dict[bool, Path] = {}
_COPY_IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc")


@pytest.fixture(autouse=True)
def _generated_app_children_run_without_redis(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    """``run_generate`` boots the generated app in a child, whose own selection
    names the Redis drivers (the ``kernel-without-redis`` lane has none)."""
    for key, value in redis_free_infra_env().items():
        monkeypatch.setenv(key, value)
    yield


def _is_probe_module(mod: str) -> bool:
    return mod == "probe" or mod.startswith("probe.")


def _purge_probe_modules() -> None:
    for name in [m for m in sys.modules if _is_probe_module(m)]:
        del sys.modules[name]


def _snapshot_sqlalchemy_state() -> tuple[set[str], set[str], frozenset[Any]]:
    return (
        set(_Base.metadata.tables),
        set(_Base.registry._class_registry),
        _base_mappers(_Base),
    )


def _restore_sqlalchemy_state(saved: tuple[set[str], set[str], frozenset[Any]]) -> None:
    saved_tables, saved_registry, saved_mappers = saved
    disposed_tables: set[str] = set()
    disposed_classes: set[type[Any]] = set()
    for mapper in _base_mappers(_Base):
        if mapper in saved_mappers:
            continue
        cls = mapper.class_
        if not _is_probe_module(getattr(cls, "__module__", "")):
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
        if entry in disposed_classes or _is_probe_module(
            getattr(entry, "__module__", "")
        ):
            _Base.registry._class_registry.pop(key, None)


def _save_settings_state() -> tuple[type[Any], dict[str, Any]]:
    target = _settings_mod.settings
    cls = object.__getattribute__(target, "__class__")
    slots: dict[str, Any] = {}
    for slot in _settings_mod._STATE_SLOTS:
        try:
            value = object.__getattribute__(target, slot)
        except AttributeError:
            continue
        slots[slot] = value.copy() if isinstance(value, (dict, set)) else value
    return cls, slots


def _restore_settings_state(saved: tuple[type[Any], dict[str, Any]]) -> None:
    target = _settings_mod.settings
    cls, slots = saved
    object.__setattr__(target, "__class__", cls)
    for slot in _settings_mod._STATE_SLOTS:
        if slot in slots:
            object.__setattr__(target, slot, slots[slot])
        else:
            with contextlib.suppress(AttributeError):
                object.__delattr__(target, slot)


def _run_generate(root: Path, *options: str) -> tuple[int, str]:
    """Run ``sandloom generate [options]`` in-process for ``root`` with full
    isolation of env, cwd, ``sys.path``, ``probe*`` modules, settings, and
    kernel config caches (only ``probe.*`` SQLAlchemy mappers are disposed so
    real ``sandloom_*`` mappers stay intact)."""
    resolved = root.resolve()
    saved_env = os.environ.copy()
    saved_cwd = os.getcwd()
    saved_path = list(sys.path)
    saved_settings = _save_settings_state()
    saved_snapshot = _module_settings._PROCESS_SNAPSHOT
    saved_env_file = _module_settings._PROCESS_ENV_FILE
    saved_app_pin = _infra_config._APP
    saved_global_pin = _infra_config._PIN
    saved_module_cache = _module_names._cache
    saved_defaulted_modules = _plugin_loader._defaulted_modules
    saved_sqlalchemy = _snapshot_sqlalchemy_state()
    saved_log_default = _log_level.requested_default()
    buf = io.StringIO()

    try:
        _log_level.request_default("WARNING")
        env_test = resolved / ".env.test"
        if env_test.is_file():
            load_dotenv(dotenv_path=env_test, override=True)
            local = resolved / ".env.test.local"
            if local.is_file():
                load_dotenv(dotenv_path=local, override=False)
            apply_test_pool_profile()
            apply_test_overrides(create_database=False)
        os.chdir(resolved)
        _purge_probe_modules()
        importlib.invalidate_caches()
        _infra_config._APP = None
        _infra_config._PIN = None
        _plugin_loader._defaulted_modules = None
        object.__setattr__(
            _settings_mod.settings, "__class__", _settings_mod._UnloadedSettings
        )
        _settings_mod._load_into(_settings_mod.settings)
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            try:
                code = generated.main(["--root", str(resolved), *options])
            except SystemExit as exc:
                raw = exc.code
                code = 0 if raw is None else (raw if isinstance(raw, int) else 1)
        return code, buf.getvalue()
    finally:
        _restore_sqlalchemy_state(saved_sqlalchemy)
        _purge_probe_modules()
        importlib.invalidate_caches()
        sys.path[:] = saved_path
        os.chdir(saved_cwd)
        os.environ.clear()
        os.environ.update(saved_env)
        _restore_settings_state(saved_settings)
        _module_settings._PROCESS_SNAPSHOT = saved_snapshot
        _module_settings._PROCESS_ENV_FILE = saved_env_file
        _infra_config._APP = saved_app_pin
        _infra_config._PIN = saved_global_pin
        _module_names._cache = saved_module_cache
        _plugin_loader._defaulted_modules = saved_defaulted_modules
        _log_level.request_default(saved_log_default)


def _app(tmp_path: Path, *, tenant_scoped: bool = True) -> tuple[Path, add.Layout]:
    """A new app with the producer module ``contacts`` and the consumer ``deals``."""
    cached = _TEMPLATES.get(tenant_scoped)
    if cached is None or not cached.is_dir():
        tpl_parent = _TEMPLATE_ROOT / ("tenant" if tenant_scoped else "no_tenant")
        if tpl_parent.exists():
            shutil.rmtree(tpl_parent)
        tpl_parent.mkdir(parents=True, exist_ok=True)
        saved_path = list(sys.path)
        try:
            generate_project("probe", tpl_parent, sample_module="notes")
            tpl_root = tpl_parent / "probe"
            tpl_where = add.layout(tpl_root, tenant_scoped=tenant_scoped)
            add.add_module("contacts", tpl_where)
            add.add_module("deals", tpl_where)
        finally:
            sys.path[:] = saved_path
            _purge_probe_modules()
        cached = tpl_root
        _TEMPLATES[tenant_scoped] = cached
    root = tmp_path / "probe"
    shutil.copytree(cached, root, ignore=_COPY_IGNORE)
    return root, add.layout(root, tenant_scoped=tenant_scoped)


def _view(root: Path) -> str:
    return (root / "probe" / "modules" / "deals" / "consumers.py").read_text()


def _view_fields(root: Path) -> list[str]:
    """The field names of the ``ContactCreated`` view, in order."""
    tree = ast.parse(_view(root))
    view = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "ContactCreated"
    )
    return [
        stmt.target.id
        for stmt in view.body
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name)
    ]


_PACKAGE = "probe_deals"


def _scaffolded_payload(root: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The payload the generated test of the ``deals`` consumer passes to
    ``deliver``. The module's own ``consumers.py`` and ``tests/`` are imported as the
    package ``probe_deals`` (its relative import resolves), and the generated test
    function runs with ``deliver`` replaced by one that keeps the event."""
    seen: list[Any] = []

    async def deliver(event: Any, **_: Any) -> int:
        seen.append(event)
        return 1  # the consumers the real deliver reports

    package = types.ModuleType(_PACKAGE)
    package.__path__ = [str(root / "probe" / "modules" / "deals")]
    monkeypatch.setitem(sys.modules, _PACKAGE, package)
    importlib.invalidate_caches()
    try:
        scaffold = importlib.import_module(f"{_PACKAGE}.tests.test_on_contact_created")
        monkeypatch.setattr(scaffold, "deliver", deliver)
        asyncio.run(
            scaffold.test_on_contact_created_applies_a_redelivered_event_once(
                None, None
            )
        )
    finally:
        for name in [m for m in sys.modules if m.startswith(f"{_PACKAGE}.")]:
            del sys.modules[name]
    assert len(seen) == 1
    payload: dict[str, Any] = seen[0].model_dump(mode="json", by_alias=True)
    return payload


def _refusals(root: Path, payload: dict[str, Any]) -> list[str]:
    """What the channel's exported schema says against ``payload`` (empty: accepted)."""
    exported = root / "probe" / "shared" / "events" / f"{CHANNEL}.json"
    schema = json.loads(exported.read_text(encoding="utf-8"))
    return [
        e.message for e in jsonschema.Draft202012Validator(schema).iter_errors(payload)
    ]


def _generate(root: Path) -> None:
    code, output = _run_generate(root)
    assert code == 0, output
    assert "C025" not in output, output  # the view agrees with its producer


def test_a_view_with_field_keeps_the_producers_required_tenant_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dogfood run: ``add event contacts ContactCreated --field name:str``, then
    ``add consumer deals <channel> --field name:str``. The view used to be ``name``
    alone and the generated test failed ``"tenant_id" is a required property``."""
    root, where = _app(tmp_path)
    add.add_event("contacts", "ContactCreated", where, ["name:str"])
    add.add_consumer("deals", CHANNEL, where, ["name:str"])
    view = _view(root)
    assert "    name: str\n    tenant_id: UUID\n" in view
    assert "# unverified" not in view  # the producer was found
    _generate(root)
    payload = _scaffolded_payload(root, monkeypatch)
    assert set(payload) == {"name", "tenant_id"}
    assert _refusals(root, payload) == []


def test_a_consumer_added_before_its_event_gets_the_tenant_id_add_event_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, where = _app(tmp_path)
    add.add_consumer("deals", CHANNEL, where, ["name:str"])
    view = _view(root)
    assert "# unverified: no producer schema was found" in view
    assert "    name: str\n    tenant_id: UUID\n" in view
    add.add_event("contacts", "ContactCreated", where, ["name:str"])
    _generate(root)
    assert _refusals(root, _scaffolded_payload(root, monkeypatch)) == []


def test_a_tenant_id_named_by_the_author_is_not_added_twice(tmp_path: Path) -> None:
    root, where = _app(tmp_path)
    add.add_consumer("deals", CHANNEL, where, ["tenant_id:UUID", "name:str"])
    assert _view(root).count("tenant_id") == 1


def test_an_app_without_tenants_gets_no_tenant_id_in_either_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``--no-tenant``: the consumer first (no schema to read) and the event first
    (the schema is read) both give the view ``name`` alone, and its test event
    passes the tenant-less schema."""
    root, where = _app(tmp_path, tenant_scoped=False)
    add.add_consumer("deals", CHANNEL, where, ["name:str"])
    assert "tenant_id" not in _view(root)
    add.add_event("contacts", "ContactCreated", where, ["name:str"])
    _generate(root)
    payload = _scaffolded_payload(root, monkeypatch)
    assert payload.keys() == {"name"}
    assert _refusals(root, payload) == []
    # The producer found in the tree: the view takes its fields and adds none.
    (root / "probe" / "modules" / "deals" / "consumers.py").unlink()
    add.add_consumer("deals", CHANNEL, where, ["name:str"])
    assert "tenant_id" not in _view(root)


def test_the_cli_takes_no_tenant_for_a_consumer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(add_cli, "run_generate", _run_generate)
    root, _ = _app(tmp_path)
    base = ["--root", str(root), "consumer", "deals", CHANNEL, "--field", "name:str"]
    assert add.main([*base, "--no-tenant"]) == 0
    assert "tenant_id" not in _view(root)
    (root / "probe" / "modules" / "deals" / "consumers.py").unlink()
    assert add.main(base) == 0
    assert "    name: str\n    tenant_id: UUID\n" in _view(root)


def _producer(root: Path, body: str) -> None:
    """A hand-written producer class in ``contacts/events.py``."""
    events = root / "probe" / "modules" / "contacts" / "events.py"
    events.write_text(
        events.read_text(encoding="utf-8")
        + f'\n\nclass ContactCreated(Event, channel="{CHANNEL}"):\n{body}',
        encoding="utf-8",
    )


@pytest.mark.parametrize("fields", [[], ["nickname:str"], ["score:int"]])
def test_a_producer_class_keeps_all_its_fields_whatever_field_names(
    tmp_path: Path, fields: list[str]
) -> None:
    """The channel's exported schema lists every field of a producer class as
    required (a defaulted one is always published), so the test event of a view
    that left one out is refused: ``--field`` cannot narrow a producer class."""
    root, where = _app(tmp_path)
    _producer(
        root,
        "    contact_id: UUID\n    nickname: str = ''\n    score: int = 0\n"
        "    tenant_id: UUID\n",
    )
    add.add_consumer("deals", CHANNEL, where, fields)
    assert _view_fields(root) == ["contact_id", "nickname", "score", "tenant_id"]


def test_a_defaulted_field_is_written_with_the_producers_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A view field with no default is SANDLOOM-C025 ("give it a default"), and
    the schema requires it: the view keeps the field with the producer's default."""
    root, where = _app(tmp_path)
    add.add_event("contacts", "ContactCreated", where, ["nickname:str", "score:int"])
    events = root / "probe" / "modules" / "contacts" / "events.py"
    text = events.read_text(encoding="utf-8")
    assert "    nickname: str\n    score: int\n" in text
    events.write_text(
        text.replace(
            "    nickname: str\n    score: int\n",
            "    nickname: str = 'anon'\n    score: int = -1\n",
        ),
        encoding="utf-8",
    )
    add.add_consumer("deals", CHANNEL, where, ["nickname:str"])
    view = _view(root)
    assert "    nickname: str = 'anon'\n    score: int = -1\n" in view
    _generate(root)  # no C025: the view agrees with its producer
    assert _refusals(root, _scaffolded_payload(root, monkeypatch)) == []


@pytest.mark.parametrize("fields", [["extra:str"], ["nickname:str", "extra:str"]])
def test_a_field_the_producer_does_not_send_is_refused(
    tmp_path: Path, fields: list[str]
) -> None:
    """``--field extra:str`` would make ``extra`` required in the view, so every
    other consumer test of the channel (and every real event) fails. The refusal
    names the producer's fields and writes nothing."""
    root, where = _app(tmp_path)
    _producer(
        root, "    contact_id: UUID\n    nickname: str = ''\n    tenant_id: UUID\n"
    )
    with pytest.raises(add.GeneratorError, match=r"does not send") as refused:
        add.add_consumer("deals", CHANNEL, where, fields)
    assert "contact_id, nickname, tenant_id" in str(refused.value)
    assert "extra" in str(refused.value)
    assert not (root / "probe" / "modules" / "deals" / "consumers.py").exists()


def test_the_cli_refuses_a_field_the_producer_does_not_send(tmp_path: Path) -> None:
    root, where = _app(tmp_path)
    add.add_event("contacts", "ContactCreated", where, ["name:str"])
    args = ["--root", str(root), "consumer", "deals", CHANNEL, "--field", "extra:str"]
    assert add.main(args) != 0
    assert not (root / "probe" / "modules" / "deals" / "consumers.py").exists()


def test_a_field_whose_type_differs_from_the_producer_is_refused(
    tmp_path: Path,
) -> None:
    """``--field name:int`` against a producer with ``name: str`` used to write
    ``name: int`` and then fail C025 on generate. Refused up front, naming the
    producer's type, with nothing written."""
    root, where = _app(tmp_path)
    add.add_event("contacts", "ContactCreated", where, ["name:str"])
    with pytest.raises(add.GeneratorError, match=r"name") as refused:
        add.add_consumer("deals", CHANNEL, where, ["name:int"])
    message = str(refused.value)
    assert "str" in message
    assert "int" in message
    assert not (root / "probe" / "modules" / "deals" / "consumers.py").exists()


def test_a_field_call_with_literal_default_is_copied_to_the_view(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``Field(default="anon")`` and positional ``Field(0, ...)`` carry literal
    defaults and are copied into the view rather than refused as computed."""
    root, where = _app(tmp_path)
    events = root / "probe" / "modules" / "contacts" / "events.py"
    events.write_text(
        "from pydantic import Field\n\n"
        + events.read_text(encoding="utf-8")
        + f'\n\nclass ContactCreated(Event, channel="{CHANNEL}"):\n'
        "    contact_id: UUID\n"
        '    nickname: str = Field(default="anon")\n'
        "    score: int = Field(0, ge=0)\n"
        "    tenant_id: UUID\n",
        encoding="utf-8",
    )
    add.add_consumer("deals", CHANNEL, where, [])
    view = _view(root)
    assert "    nickname: str = 'anon'\n    score: int = 0\n" in view
    _generate(root)  # no C025
    assert _refusals(root, _scaffolded_payload(root, monkeypatch)) == []


def test_a_field_call_with_computed_default_is_still_refused(tmp_path: Path) -> None:
    """``Field(default_factory=...)`` has no literal default: refused."""
    root, where = _app(tmp_path)
    events = root / "probe" / "modules" / "contacts" / "events.py"
    events.write_text(
        "from uuid import UUID\n\n"
        "from pydantic import Field\n\n"
        "from sandloom.sdk import Event\n\n\n"
        f'class ContactCreated(Event, channel="{CHANNEL}"):\n'
        "    contact_id: UUID\n"
        "    nickname: str = Field(default_factory=str)\n"
        "    tenant_id: UUID\n",
        encoding="utf-8",
    )
    with pytest.raises(add.GeneratorError, match="nickname a computed default"):
        add.add_consumer("deals", CHANNEL, where, [])
    assert not (root / "probe" / "modules" / "deals" / "consumers.py").exists()


@pytest.mark.parametrize("fields", [[], ["nickname:str"]])
def test_a_computed_default_of_a_producer_class_is_refused(
    tmp_path: Path, fields: list[str]
) -> None:
    """A default such as ``str()`` cannot be copied into a view, yet the schema
    requires the field and a view field without a default is C025: refused,
    nothing written, rather than a view the check then rejects."""
    root, where = _app(tmp_path)
    _producer(
        root, "    contact_id: UUID\n    nickname: str = str()\n    tenant_id: UUID\n"
    )
    with pytest.raises(add.GeneratorError, match="nickname a computed default"):
        add.add_consumer("deals", CHANNEL, where, fields)
    assert not (root / "probe" / "modules" / "deals" / "consumers.py").exists()


def test_a_view_of_an_exported_schema_keeps_its_required_properties(
    tmp_path: Path,
) -> None:
    """A producer in another repository: only ``<app>/shared/events/<channel>.json``
    is here, and its ``required`` list is what the view must keep."""
    root, where = _app(tmp_path)
    assert where.shared_dir is not None
    exported = where.shared_dir / "events" / f"{CHANNEL}.json"
    exported.parent.mkdir(parents=True, exist_ok=True)
    exported.write_text(
        json.dumps(
            {
                "type": "object",
                "properties": {
                    "contact_id": {"type": "string", "format": "uuid"},
                    "nickname": {"type": "string", "default": ""},
                    "note": {"type": "string", "default": ""},
                    "tenant_id": {"type": "string", "format": "uuid"},
                },
                "required": ["contact_id", "tenant_id"],
            }
        ),
        encoding="utf-8",
    )
    add.add_consumer("deals", CHANNEL, where, ["nickname:str"])
    view = _view(root)
    assert "    contact_id: UUID\n    nickname: str = ''\n    tenant_id: UUID\n" in view
    assert "note" not in view  # not required, not named: narrowed away
    assert "# unverified" not in view


def test_an_exported_optional_property_keeps_its_schema_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The schema's ``default`` is the view's default (including a JSON integer
    default on a ``number`` property). An optional property with no ``default``
    key becomes ``T | None = None``. An optional property with a non-scalar
    ``default`` is left out when unnamed and refused when named."""
    root, where = _app(tmp_path)
    assert where.shared_dir is not None
    exported = where.shared_dir / "events" / f"{CHANNEL}.json"
    exported.parent.mkdir(parents=True, exist_ok=True)
    exported.write_text(
        json.dumps(
            {
                "type": "object",
                "properties": {
                    "contact_id": {"type": "string", "format": "uuid"},
                    "nickname": {"type": "string", "default": "anon"},
                    "vip": {"type": "boolean", "default": False},
                    "rate": {"type": "number", "default": 0},
                    "created": {"type": "string"},
                    "ref": {
                        "type": "string",
                        "format": "uuid",
                        "default": "00000000-0000-0000-0000-000000000000",
                    },
                    "tenant_id": {"type": "string", "format": "uuid"},
                },
                "required": ["contact_id", "tenant_id"],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(add.GeneratorError, match="default"):
        add.add_consumer("deals", CHANNEL, where, ["ref:UUID"])
    with pytest.raises(add.GeneratorError, match=r"created.*str"):
        add.add_consumer("deals", CHANNEL, where, ["created:int"])
    add.add_consumer("deals", CHANNEL, where, [])
    view = _view(root)
    assert (
        "    nickname: str = 'anon'\n"
        "    vip: bool = False\n"
        "    rate: float = 0.0\n"
        "    created: str | None = None\n"
    ) in view
    assert "ref: " not in view
    assert _refusals(root, _scaffolded_payload(root, monkeypatch)) == []


def test_an_exported_optional_property_without_default_can_be_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Naming an optional property with no ``default`` key via ``--field``
    writes ``T | None = None`` and imports ``T`` when needed."""
    root, where = _app(tmp_path)
    assert where.shared_dir is not None
    exported = where.shared_dir / "events" / f"{CHANNEL}.json"
    exported.parent.mkdir(parents=True, exist_ok=True)
    exported.write_text(
        json.dumps(
            {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "owner_id": {"type": "string", "format": "uuid"},
                    "note": {"type": "string"},
                },
                "required": ["name"],
            }
        ),
        encoding="utf-8",
    )
    add.add_consumer("deals", CHANNEL, where, ["owner_id:UUID"])
    view = _view(root)
    assert "from uuid import UUID" in view
    assert "    name: str\n    owner_id: UUID | None = None\n" in view
    assert "note" not in view
    assert _refusals(root, _scaffolded_payload(root, monkeypatch)) == []
