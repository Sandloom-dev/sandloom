"""Unit tests for :mod:`sandloom.core.testing.template_db`."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from sandloom.core.testing import template_db
from sandloom.core.testing.template_db import (
    clone_from_template,
    cloned_database,
    drop_database_safe,
    ensure_template_database,
    is_postgres_url,
    template_database_name,
    validate_identifier,
)

PG_URL = "postgresql+asyncpg://u:p@localhost:5433/sandloom_test"


class _FakeSQL:
    """Minimal stand-in for ``psycopg2.sql`` that records structured parts."""

    def __init__(self, template: str, args: tuple[Any, ...] = ()) -> None:
        self.template = template
        self.args = args

    def format(self, *args: Any) -> _FakeSQL:
        return _FakeSQL(self.template, args)

    def render(self) -> str:
        rendered = [a.render() if hasattr(a, "render") else str(a) for a in self.args]
        return self.template.format(*rendered)


class _FakeIdentifier:
    def __init__(self, value: str) -> None:
        self.value = value

    def render(self) -> str:
        return f'"{self.value}"'


class _FakeSyntaxError(Exception):
    pass


class _FakeDuplicateDatabase(Exception):
    pass


class _FakeObjectInUse(Exception):
    pass


class _FakePgError(Exception):
    pass


class _FakeErrors:
    SyntaxError = _FakeSyntaxError
    DuplicateDatabase = _FakeDuplicateDatabase
    ObjectInUse = _FakeObjectInUse


class _FakeSQLModule:
    SQL = _FakeSQL
    Identifier = _FakeIdentifier


class _FakeCursor:
    def __init__(self, conn: _FakeConn) -> None:
        self._conn = conn
        self._result: tuple[Any, ...] | None = None

    def __enter__(self) -> _FakeCursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, statement: Any, params: Any = None) -> None:
        rendered = statement.render() if hasattr(statement, "render") else statement
        self._conn.executed.append((rendered, params))
        if self._conn.handler is not None:
            self._result = self._conn.handler(rendered, params)
        else:
            self._result = None

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._result


class _FakeConn:
    def __init__(self, handler: Any = None) -> None:
        self.autocommit = False
        self.closed = False
        self.executed: list[tuple[str, Any]] = []
        self.handler = handler

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self)

    def close(self) -> None:
        self.closed = True


class _FakePsycopg2:
    Error = _FakePgError

    def __init__(self, handler: Any = None) -> None:
        self.handler = handler
        self.connections: list[tuple[str, int, _FakeConn]] = []

    def connect(self, dsn: str, connect_timeout: int = 5) -> _FakeConn:
        conn = _FakeConn(self.handler)
        self.connections.append((dsn, connect_timeout, conn))
        return conn


def _patch_pg(monkeypatch: pytest.MonkeyPatch, handler: Any = None) -> _FakePsycopg2:
    fake = _FakePsycopg2(handler)
    monkeypatch.setattr(template_db, "psycopg2", fake)
    monkeypatch.setattr(template_db, "errors", _FakeErrors)
    monkeypatch.setattr(template_db, "sql", _FakeSQLModule)
    return fake


# --------------------------------------------------------------------------- #
# naming & validation
# --------------------------------------------------------------------------- #


def test_template_database_name_is_deterministic_and_bounded() -> None:
    first = template_database_name("sandloom_tpl", "rev_001")
    second = template_database_name("sandloom_tpl", "rev_001")
    other_key = template_database_name("sandloom_tpl", "rev_002")
    other_prefix = template_database_name("other_tpl", "rev_001")

    assert first == second
    assert first != other_key
    assert first != other_prefix
    assert first.startswith("sandloom_tpl_")
    assert validate_identifier(first) == first

    long_name = template_database_name("a" * 63, "rev_001")
    assert len(long_name) <= 63
    assert validate_identifier(long_name) == long_name

    # Distinct long prefixes with the same truncated stem still get distinct hashes.
    long_a = template_database_name("x" * 60 + "a", "same")
    long_b = template_database_name("x" * 60 + "b", "same")
    assert long_a != long_b
    assert len(long_a) <= 63
    assert len(long_b) <= 63


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "1leading_digit",
        "UpperCase",
        "has-hyphen",
        "has space",
        'quote"inject',
        "semi;DROP TABLE x;--",
        "a" * 64,
        "non_ascii_é",
    ],
)
def test_validate_identifier_rejects_unsafe_names(bad: str) -> None:
    with pytest.raises(ValueError, match="invalid database identifier"):
        validate_identifier(bad)


def test_template_database_name_rejects_bad_prefix() -> None:
    with pytest.raises(ValueError, match="invalid database identifier"):
        template_database_name("bad;prefix", "rev_001")


def test_is_postgres_url() -> None:
    assert is_postgres_url("postgresql+asyncpg://u:p@localhost/db")
    assert is_postgres_url("postgresql://u:p@localhost/db")
    assert is_postgres_url("postgres://u:p@localhost/db")
    assert not is_postgres_url("sqlite:///tmp/test.db")
    assert not is_postgres_url("sqlite+aiosqlite:///:memory:")
    assert not is_postgres_url("mysql://u:p@localhost/db")
    assert not is_postgres_url("")


# --------------------------------------------------------------------------- #
# PostgreSQL (mocked driver)
# --------------------------------------------------------------------------- #


def test_ensure_template_creates_once_under_advisory_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[str] = []
    init_calls: list[str] = []

    def handler(stmt: str, params: Any) -> tuple[Any, ...] | None:
        if "FROM pg_database" in stmt:
            return (1,) if params[0] in created else None
        if stmt.startswith("CREATE DATABASE "):
            created.append(stmt.split('"')[1])
            return None
        if "FROM pg_stat_activity" in stmt:
            return (1,)
        return None

    fake = _patch_pg(monkeypatch, handler)

    tpl = ensure_template_database(
        PG_URL, schema_key="v1", init_fn=init_calls.append, prefix="tpl_test"
    )
    again = ensure_template_database(
        PG_URL, schema_key="v1", init_fn=init_calls.append, prefix="tpl_test"
    )

    assert tpl == again
    assert len(init_calls) == 1
    assert init_calls[0] == f"postgresql+asyncpg://u:p@localhost:5433/{tpl}"

    # First call locked, created, initialized, terminated stray backend, unlocked.
    dsn, timeout, first_conn = fake.connections[0]
    assert dsn == "postgresql://u:p@localhost:5433/postgres"
    assert timeout == template_db.CONNECT_TIMEOUT
    assert first_conn.autocommit is True
    assert first_conn.closed is True
    stmts = [s for s, _ in first_conn.executed]
    assert stmts[0] == "SELECT pg_advisory_lock(%s)"
    assert f'CREATE DATABASE "{tpl}"' in stmts
    assert any("pg_terminate_backend" in s for s in stmts)
    assert stmts[-1] == "SELECT pg_advisory_unlock(%s)"

    # Second call saw the existing template and skipped CREATE DATABASE and init_fn.
    second_stmts = [s for s, _ in fake.connections[1][2].executed]
    assert second_stmts == [
        "SELECT pg_advisory_lock(%s)",
        "SELECT 1 FROM pg_database WHERE datname = %s",
        "SELECT pg_advisory_unlock(%s)",
    ]


def test_ensure_template_handles_duplicate_database_race(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    init_calls: list[str] = []

    def handler(stmt: str, params: Any) -> tuple[Any, ...] | None:
        if "FROM pg_database" in stmt:
            return None
        if stmt.startswith("CREATE DATABASE "):
            raise _FakeDuplicateDatabase("already exists")
        return None

    fake = _patch_pg(monkeypatch, handler)

    tpl = ensure_template_database(PG_URL, schema_key="race", init_fn=init_calls.append)
    assert tpl.startswith("sandloom_tpl_")
    assert init_calls == []
    stmts = [s for s, _ in fake.connections[0][2].executed]
    assert stmts[-1] == "SELECT pg_advisory_unlock(%s)"


def test_ensure_template_drops_partial_template_when_init_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(stmt: str, params: Any) -> tuple[Any, ...] | None:
        if "FROM pg_database" in stmt:
            return None
        return None

    fake = _patch_pg(monkeypatch, handler)

    def boom(_url: str) -> None:
        raise RuntimeError("migration exploded")

    with pytest.raises(RuntimeError, match="migration exploded"):
        ensure_template_database(PG_URL, schema_key="broken", init_fn=boom)

    stmts = [s for s, _ in fake.connections[0][2].executed]
    tpl = template_database_name("sandloom_tpl", "broken")
    assert f'CREATE DATABASE "{tpl}"' in stmts
    assert f'DROP DATABASE IF EXISTS "{tpl}" WITH (FORCE)' in stmts
    assert stmts[-1] == "SELECT pg_advisory_unlock(%s)"


def test_ensure_template_skips_terminate_when_no_idle_backends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _patch_pg(monkeypatch, lambda _stmt, _params: None)

    ensure_template_database(PG_URL, schema_key="clean", init_fn=lambda _url: None)

    stmts = [s for s, _ in fake.connections[0][2].executed]
    assert any("FROM pg_stat_activity" in s for s in stmts)
    assert not any("pg_terminate_backend" in s for s in stmts)


def test_clone_from_template_retries_once_on_object_in_use(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts = 0

    def handler(stmt: str, params: Any) -> tuple[Any, ...] | None:
        nonlocal attempts
        if stmt.startswith("CREATE DATABASE "):
            attempts += 1
            if attempts == 1:
                raise _FakeObjectInUse("template in use")
        return None

    fake = _patch_pg(monkeypatch, handler)

    url = clone_from_template(PG_URL, "tpl_base", "clone_one")
    assert url == "postgresql+asyncpg://u:p@localhost:5433/clone_one"
    assert attempts == 2
    stmts = [s for s, _ in fake.connections[0][2].executed]
    assert stmts[0] == 'CREATE DATABASE "clone_one" TEMPLATE "tpl_base"'
    assert "pg_terminate_backend" in stmts[1]
    assert stmts[2] == 'CREATE DATABASE "clone_one" TEMPLATE "tpl_base"'


def test_drop_database_safe_falls_back_when_force_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(stmt: str, params: Any) -> tuple[Any, ...] | None:
        if "WITH (FORCE)" in stmt:
            raise _FakeSyntaxError('syntax error at or near "WITH"')
        return None

    fake = _patch_pg(monkeypatch, handler)

    assert drop_database_safe(PG_URL, "clone_old") is True
    stmts = [s for s, _ in fake.connections[0][2].executed]
    assert stmts[0] == 'DROP DATABASE IF EXISTS "clone_old" WITH (FORCE)'
    assert "pg_terminate_backend" in stmts[1]
    assert stmts[2] == 'DROP DATABASE IF EXISTS "clone_old"'


def test_cloned_database_cleans_up_when_body_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _patch_pg(monkeypatch, lambda _stmt, _params: None)
    seen_url: list[str] = []

    with pytest.raises(AssertionError, match="test failed"):
        with cloned_database(
            PG_URL,
            schema_key="v2",
            init_fn=lambda _url: None,
            prefix="suite_tpl",
            clone_name="suite_clone_1",
        ) as url:
            seen_url.append(url)
            raise AssertionError("test failed")

    assert seen_url == ["postgresql+asyncpg://u:p@localhost:5433/suite_clone_1"]
    all_stmts = [s for _, _, conn in fake.connections for s, _ in conn.executed]
    tpl = template_database_name("suite_tpl", "v2")
    assert f'CREATE DATABASE "suite_clone_1" TEMPLATE "{tpl}"' in all_stmts
    assert 'DROP DATABASE IF EXISTS "suite_clone_1" WITH (FORCE)' in all_stmts
    assert all(conn.closed for _, _, conn in fake.connections)


def test_clone_and_drop_reject_unsafe_identifiers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _patch_pg(monkeypatch)
    with pytest.raises(ValueError, match="invalid database identifier"):
        clone_from_template(PG_URL, "good_tpl", 'bad"name')
    with pytest.raises(ValueError, match="invalid database identifier"):
        clone_from_template(PG_URL, "bad;tpl", "good_dst")
    with pytest.raises(ValueError, match="invalid database identifier"):
        drop_database_safe(PG_URL, "bad-name")
    assert fake.connections == []


# --------------------------------------------------------------------------- #
# SQLite (real files) & non-PG no-ops
# --------------------------------------------------------------------------- #


def _init_sqlite(url: str) -> None:
    path = url.split(":///", 1)[1]
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO items (name) VALUES ('seed')")
        conn.commit()
    finally:
        conn.close()


def test_sqlite_template_copy_isolation_and_cleanup(tmp_path: Path) -> None:
    base_db = tmp_path / "base.db"
    base_url = f"sqlite:///{base_db}"
    init_calls = 0

    def init_once(url: str) -> None:
        nonlocal init_calls
        init_calls += 1
        _init_sqlite(url)

    with cloned_database(
        base_url, schema_key="s1", init_fn=init_once, clone_name="clone_a"
    ) as clone_a_url:
        clone_a_path = Path(clone_a_url.split(":///", 1)[1])
        assert clone_a_path.exists()
        conn = sqlite3.connect(clone_a_path)
        try:
            conn.execute("INSERT INTO items (name) VALUES ('mutated')")
            conn.commit()
            rows = conn.execute("SELECT name FROM items ORDER BY id").fetchall()
        finally:
            conn.close()
        assert rows == [("seed",), ("mutated",)]

    # Clone file removed on exit, including any SQLite sidecars.
    assert not clone_a_path.exists()

    # Second clone reuses the built template and does NOT see 'mutated'.
    with cloned_database(
        base_url, schema_key="s1", init_fn=init_once, clone_name="clone_b"
    ) as clone_b_url:
        clone_b_path = Path(clone_b_url.split(":///", 1)[1])
        conn = sqlite3.connect(clone_b_path)
        try:
            rows = conn.execute("SELECT name FROM items ORDER BY id").fetchall()
        finally:
            conn.close()
        assert rows == [("seed",)]

    assert init_calls == 1
    assert not clone_b_path.exists()


def test_sqlite_drop_removes_sidecars(tmp_path: Path) -> None:
    base_url = f"sqlite:///{tmp_path / 'base.db'}"
    main_file = tmp_path / "orphan.db"
    main_file.write_bytes(b"db")
    for ext in ("-wal", "-shm", "-journal"):
        tmp_path.joinpath(f"orphan.db{ext}").write_bytes(b"sidecar")

    assert drop_database_safe(base_url, "orphan") is True
    assert not main_file.exists()
    for ext in ("-wal", "-shm", "-journal"):
        assert not tmp_path.joinpath(f"orphan.db{ext}").exists()
    assert drop_database_safe(base_url, "orphan") is False


def test_sqlite_cleanup_runs_when_body_raises(tmp_path: Path) -> None:
    base_url = f"sqlite:///{tmp_path / 'base.db'}"
    created_path: Path | None = None

    with pytest.raises(RuntimeError, match="boom"):
        with cloned_database(
            base_url, schema_key="err", init_fn=_init_sqlite, clone_name="clone_err"
        ) as url:
            created_path = Path(url.split(":///", 1)[1])
            assert created_path.exists()
            raise RuntimeError("boom")

    assert created_path is not None
    assert not created_path.exists()


@pytest.mark.parametrize("url", ["sqlite:///:memory:", "mysql://u:p@h/db", ""])
def test_non_pg_non_file_sqlite_is_noop(url: str) -> None:
    called = False

    def init_fn(_url: str) -> None:
        nonlocal called
        called = True

    tpl = ensure_template_database(url, schema_key="k", init_fn=init_fn)
    assert tpl.startswith("sandloom_tpl_")
    assert called is False
    assert clone_from_template(url, tpl, "dst") == url
    assert drop_database_safe(url, "dst") is False

    with cloned_database(url, schema_key="k", init_fn=init_fn) as yielded:
        assert yielded == url
    assert called is False
