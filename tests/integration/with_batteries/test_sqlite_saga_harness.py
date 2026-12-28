"""Nested write units on a database whose writers are serial (SQLite).

Spec ``design/infra-agnostic/spec.md``, "Slice 8c, as built", option (a): a
local contract call, a saga step's marker unit or a child ``open_uow()``
inside a unit of the same task, on the same instance, runs as a SAVEPOINT on
the caller's connection. It commits with the caller: an outer rollback undoes
its rows, its outbox rows and its command-log claim, and its post-commit
stages (outbox dispatch, ``on_commit``) run only after the outer COMMIT. Its
own failure rolls back to the savepoint, and the caller continues. PostgreSQL
(no ``serial_writers``) still opens a fresh, independent unit.

Moved from ``sandloom/core/tests/test_sqlite_nested_units.py`` (KB-05): these tests need
the bundled modules, so they run where the batteries are installed.
"""

from __future__ import annotations

import importlib
import importlib.util
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from sandloom.core._internal.db_provider import get_db
from sandloom.core.sql_alchemy.base import Base
from sandloom.core.testing._uow import (
    bind_test_uow,
    contract_session_per_request,
    shared_request_unit,
)
from sandloom.core.testing.database import (
    open_test_engine,
    open_test_session,
    reset_schema,
)
from sandloom.core.testing.fixtures import *  # noqa: F403 - sandloom_app / sandloom_core fixtures
from sandloom.core.testing.sagas import open_saga_harness

_CLIENT_TEST_PATH = (
    Path(__file__).resolve().with_name("test_saga_harness_with_client.py")
)


def _load_client_test_module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "sandloom_test_saga_harness_with_client", _CLIENT_TEST_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def test_saga_steps_run_on_the_sqlite_test_harness(
    tmp_path: Path,
    sandloom_app: Any,
    sandloom_core: Any,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real saga protocol (``saga_harness``) on a SQLite test database:
    each step's units nest in the transition's unit and commit with it."""
    url = f"sqlite+aiosqlite:///{tmp_path / 'saga_test.db'}"
    monkeypatch.setenv("SANDLOOM_TEST_DATABASE_URL", url)
    monkeypatch.setenv("DATABASE_URL", url)

    protocol = importlib.import_module("sandloom.core.tests.test_sagas_protocol")
    recovery = importlib.import_module("sandloom.core.tests.test_sagas_recovery")
    with_client = _load_client_test_module()

    async with open_test_engine(url) as db_engine:
        for step_fn in (
            protocol.test_happy_path_runs_every_step_once_with_derived_keys,
            protocol.test_duplicate_deliveries_never_run_a_step_twice,
            recovery.test_refused_before_the_pivot_compensates_the_applied_steps,
        ):
            await reset_schema(db_engine, Base.metadata)
            async with open_saga_harness(sandloom_core) as harness:
                await step_fn(harness)

        await reset_schema(db_engine, Base.metadata)
        async with (
            open_saga_harness(sandloom_core) as harness,
            open_test_session(db_engine) as db,
        ):

            async def _override_get_db() -> AsyncIterator[Any]:
                with bind_test_uow(db):
                    yield db

            sandloom_app.dependency_overrides[get_db] = _override_get_db
            try:
                with (
                    shared_request_unit(sandloom_core, db),
                    contract_session_per_request(sandloom_app.router, db),
                ):
                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=sandloom_app),
                        base_url="http://test",
                    ) as http:
                        await with_client.test_a_saga_run_between_requests_waits_for_no_lock(
                            harness, http, db, db_engine, caplog, monkeypatch
                        )
            finally:
                sandloom_app.dependency_overrides.pop(get_db, None)
