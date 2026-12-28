"""Real ``pg_dump`` -> ``pg_restore`` round trip for ``sandloom backup verify``.

Split from ``src/sandloom/core/tests/test_backup_cli.py``: requires a real
PostgreSQL server and client binary (``SANDLOOM_TEST_PG_CLIENT`` and
``SANDLOOM_TEST_PG_CLIENT_URL``), so it lives with integration tests.
"""

from __future__ import annotations

import os
import shlex
import subprocess
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from sandloom.core.migrations.backup import (
    CORE_VERSION_TABLE,
    command_restorer,
    verify_dump,
)
from sandloom.core.migrations.migrations import core_chain_dir
from sandloom.core.testing import reload_test_env
from sandloom.core.testing.migrations import (
    migrate_module,
    run_sql,
    temporary_database,
    upgrade_core_chain,
)

pytestmark = [pytest.mark.integration, pytest.mark.slow]

REPO = Path(__file__).resolve().parents[2]
IDENTITY_CHAIN = (
    "sandloom_identity",
    str(REPO / "src" / "sandloom_identity" / "migrations"),
    "alembic_version_identity",
)
ENV_TEST = REPO / ".env.test"
CHAINS = [("core", str(core_chain_dir()), CORE_VERSION_TABLE), IDENTITY_CHAIN]


@pytest.fixture(scope="module", autouse=True)
def _load_test_env() -> Iterator[None]:
    saved = os.environ.copy()
    if ENV_TEST.exists():
        reload_test_env(ENV_TEST)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved)


def _server_url() -> str:
    url = os.getenv("DATABASE_URL")
    if not url:
        pytest.skip("DATABASE_URL not configured")
    return url


def _migrate(url: str, identity_revision: str = "head") -> None:
    upgrade_core_chain(url)
    migrate_module(url, "sandloom_identity", identity_revision)


def test_real_pg_dump_round_trip(tmp_path: Path) -> None:
    client = os.getenv("SANDLOOM_TEST_PG_CLIENT")
    client_url = os.getenv("SANDLOOM_TEST_PG_CLIENT_URL")
    if not client or not client_url:
        pytest.skip("SANDLOOM_TEST_PG_CLIENT / SANDLOOM_TEST_PG_CLIENT_URL not set")
    with temporary_database(_server_url()) as source:
        _migrate(source)
        run_sql(
            source,
            "INSERT INTO users (id, email, full_name, is_active, is_superuser, "
            "is_verified) VALUES (gen_random_uuid(), 'dump@example.com', 'D', "
            "true, false, true)",
        )
        name = urlsplit(source).path.lstrip("/")
        parts = urlsplit(client_url)
        dsn = parts._replace(path=f"/{name}").geturl()
        dump = tmp_path / "source.dump"
        with dump.open("wb") as out:
            subprocess.run(
                [*shlex.split(client.replace(" -i", "")), "pg_dump", "-Fc", dsn],
                stdout=out,
                check=True,
            )
    report = verify_dump(
        dump,
        server_url=_server_url(),
        chains=CHAINS,
        restorer=command_restorer(
            pg_restore=f"{client} pg_restore", restore_url=client_url
        ),
    )
    assert report.ok, report.as_dict()
