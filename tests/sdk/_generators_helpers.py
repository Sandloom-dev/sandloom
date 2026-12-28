"""Shared fixtures and helpers for the ``test_sdk_generators*.py`` suite.

Split from ``test_sdk_generators.py`` into four balanced files so xdist
``--dist loadfile`` runs the generator tests across four workers in parallel
instead of serialising them on one worker.
"""

from __future__ import annotations

import atexit
import contextlib
import importlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from dotenv import load_dotenv

import sandloom.core.config.module_settings as _module_settings
import sandloom.core.config.settings as _settings_mod
import sandloom.core.descriptors.module_names as _module_names
import sandloom.core.infra.config as _infra_config
import sandloom.core.loader.plugin_loader as _plugin_loader
from sandloom.core.cli import add, generated
from sandloom.core.cli.project import generate_project
from sandloom.core.observability import log_level as _log_level
from sandloom.core.sql_alchemy.base import Base as _Base
from sandloom.core.sql_alchemy.base import base_mappers as _base_mappers
from sandloom.core.testing.connections import apply_test_pool_profile
from sandloom.core.testing.workers import apply_test_overrides
from sandloom.core.tests._root_support import redis_free_infra_env

BACKEND = Path(__file__).resolve().parents[2]
SDK = BACKEND / "src" / "sandloom" / "sdk"
EXAMPLES = BACKEND / "examples"
CELERY_INSTALLED = importlib.util.find_spec("sandloom_celery") is not None

_TEMPLATE_ROOT = Path(tempfile.mkdtemp(prefix="sandloom-sdk-gen-tpl-"))
atexit.register(shutil.rmtree, _TEMPLATE_ROOT, True)
_TEMPLATES: dict[str, Path] = {}
_COPY_IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc")

DROP_RECORD = (
    '    @command(idempotency_key="operation_key")\n'
    "    async def record(self, amount: int, operation_key: str) -> int:\n"
    "        return amount\n"
)


def _purge_probe_modules() -> None:
    for name in [m for m in sys.modules if m == "probe" or m.startswith("probe.")]:
        del sys.modules[name]


@contextmanager
def isolate_probe_app() -> Iterator[None]:
    """A test that imports the generated ``probe`` app (the split smoke does)
    leaves its package in ``sys.modules``, its root on ``sys.path``, and its
    models on ``Base.metadata``; a later test generating another ``probe`` app
    would then import the stale one (SANDLOOM-T019) or collide on its tables.
    Restore all three after each test."""
    path = list(sys.path)
    saved_sqlalchemy = _snapshot_sqlalchemy_state()
    try:
        yield
    finally:
        _restore_sqlalchemy_state(saved_sqlalchemy)
        sys.path[:] = path
        _purge_probe_modules()


def set_redis_free_infra_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The ``sandloom generate`` child of ``app`` boots the generated app,
    whose own selection names the Redis drivers: without ``sandloom-redis``
    (``kernel-without-redis``) those instances are the ``memory`` drivers."""
    for key, value in redis_free_infra_env().items():
        monkeypatch.setenv(key, value)


def _is_probe_module(mod: str) -> bool:
    return mod == "probe" or mod.startswith("probe.")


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


def run_generate(root: Path, *options: str) -> tuple[int, str]:
    """Run ``sandloom generate [options]`` in-process for ``root`` with full
    isolation of env, cwd, ``sys.path``, ``probe*`` modules, settings, and
    kernel config caches (merges stderr into stdout like ``add.run_generate``).

    Real CLI -> subprocess boundary coverage stays on ``add.main(...)`` tests
    (``test_sandloom_add_runs_generate_at_the_end``,
    ``test_sandloom_add_with_no_tenant_generates_and_checks_clean``,
    ``test_sandloom_add_module_takes_entity_empty_and_settings``).
    """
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


def _cached_tree(key: str, builder: Callable[[Path], Path], tmp_path: Path) -> Path:
    cached = _TEMPLATES.get(key)
    if cached is None or not cached.is_dir():
        tpl_parent = _TEMPLATE_ROOT / key
        if tpl_parent.exists():
            shutil.rmtree(tpl_parent)
        tpl_parent.mkdir(parents=True, exist_ok=True)
        with isolate_probe_app():
            cached = builder(tpl_parent)
        _TEMPLATES[key] = cached
    dest = tmp_path / "probe"
    shutil.copytree(cached, dest, ignore=_COPY_IGNORE)
    return dest


def _build_app(target_parent: Path, *, everything: bool) -> Path:
    generate_project("probe", target_parent, sample_module="notes")
    root = target_parent / "probe"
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
            # (``test_add_task_*`` in ``test_sdk_generators.py``).
            add.add_task("stats", "purge", where, periodic="0 3 * * *")
            add.add_task("stats", "rollup", where, periodic="*/15 * * * *")
            add.add_task("notes", "reindex", where)
        # What `sandloom add` runs last, naming what it created as drafts.
        code, output = run_generate(root, *add.draft_options(add.own_modules(root)))
        assert code == 0, output
    return root


def _build_app_with_provider(target_parent: Path) -> Path:
    root = app(target_parent, everything=False)
    where = add.layout(root)
    add.add_module("stats", where)
    add.add_contract("stats", "quota", where)
    code, output = run_generate(root, *add.draft_options(add.own_modules(root)))
    assert code == 0, output
    return root


def _build_provider_app(target_parent: Path) -> Path:
    root, where = app_with_provider(target_parent)
    add.add_event("notes", "NoteArchived", where, ["note_id:UUID", "reason:str"])
    code, output = run_generate(root)
    assert code == 0, output
    return root


def app(tmp_path: Path, *, everything: bool = True, fresh: bool = False) -> Path:
    if fresh:
        return _build_app(tmp_path, everything=everything)
    key = f"app_true_celery_{int(CELERY_INSTALLED)}" if everything else "app_false"
    return _cached_tree(
        key, lambda parent: _build_app(parent, everything=everything), tmp_path
    )


def run(argv: list[str], cwd: Path, env: dict[str, str] | None = None) -> str:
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


def app_with_provider(tmp_path: Path) -> tuple[Path, add.Layout]:
    """An app whose ``stats`` module provides ``stats.quota.v1`` (generated)."""
    root = _cached_tree("app_with_provider", _build_app_with_provider, tmp_path)
    return root, add.layout(root)


def snapshot(root: Path, module: str, name: str) -> dict[str, Any]:
    path = root / "probe" / "modules" / module / name
    return dict(json.loads(path.read_text(encoding="utf-8")))


def edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, old
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def provider_app(tmp_path: Path) -> Path:
    """An app whose ``stats`` module provides the contract ``stats.quota.v1``
    and whose ``notes`` module produces ``notes.note.archived.v1``."""
    return _cached_tree("provider_app", _build_provider_app, tmp_path)
