"""Shared fixtures and helpers for the ``test_sdk_generators*.py`` suite.

Split from ``test_sdk_generators.py`` into four balanced files so xdist
``--dist loadfile`` runs the generator tests across four workers in parallel
instead of serialising them on one worker.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from sandloom.core.cli import add
from sandloom.core.cli.project import generate_project
from sandloom.core.tests._root_support import redis_free_infra_env

BACKEND = Path(__file__).resolve().parents[2]
SDK = BACKEND / "src" / "sandloom" / "sdk"
EXAMPLES = BACKEND / "examples"
CELERY_INSTALLED = importlib.util.find_spec("sandloom_celery") is not None

DROP_RECORD = (
    '    @command(idempotency_key="operation_key")\n'
    "    async def record(self, amount: int, operation_key: str) -> int:\n"
    "        return amount\n"
)


@contextmanager
def isolate_probe_app() -> Iterator[None]:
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


def set_redis_free_infra_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The ``sandloom generate`` child of ``app`` boots the generated app,
    whose own selection names the Redis drivers: without ``sandloom-redis``
    (``kernel-without-redis``) those instances are the ``memory`` drivers."""
    for key, value in redis_free_infra_env().items():
        monkeypatch.setenv(key, value)


def app(tmp_path: Path, *, everything: bool = True) -> Path:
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
            # (``test_add_task_*`` in ``test_sdk_generators.py``).
            add.add_task("stats", "purge", where, periodic="0 3 * * *")
            add.add_task("stats", "rollup", where, periodic="*/15 * * * *")
            add.add_task("notes", "reindex", where)
        # What `sandloom add` runs last, naming what it created as drafts.
        code, output = add.run_generate(root, *add.draft_options(add.own_modules(root)))
        assert code == 0, output
    return root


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
    root = app(tmp_path, everything=False)
    where = add.layout(root)
    add.add_module("stats", where)
    add.add_contract("stats", "quota", where)
    code, output = add.run_generate(root, *add.draft_options(add.own_modules(root)))
    assert code == 0, output
    return root, where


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
    root, where = app_with_provider(tmp_path)
    add.add_event("notes", "NoteArchived", where, ["note_id:UUID", "reason:str"])
    code, output = add.run_generate(root)
    assert code == 0, output
    return root
