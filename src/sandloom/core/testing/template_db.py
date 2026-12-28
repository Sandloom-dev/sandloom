"""Reusable ``CREATE DATABASE ... TEMPLATE`` helper for test suites.

Suites that need clean migrated/DDL databases per test or per deployment can
build one deterministic template database and clone it cheaply instead of
re-running migrations or DDL every time:

* :func:`template_database_name` — deterministic PostgreSQL identifier keyed by
  a short SHA-256 fingerprint of ``(prefix, schema_key)``;
* :func:`ensure_template_database` — creates the template once under a
  PostgreSQL advisory lock (handling ``DuplicateDatabase`` races safely), runs
  ``init_fn(template_url)``, drops the template if initialization fails, and
  clears any stray backends left connected to it;
* :func:`clone_from_template` — ``CREATE DATABASE <dst> TEMPLATE <tpl>``,
  terminating idle backends on ``<tpl>`` and retrying once only if PostgreSQL
  reports ``ObjectInUse``;
* :func:`drop_database_safe` — ``DROP DATABASE IF EXISTS <dst> WITH (FORCE)``,
  falling back to terminating backends + plain ``DROP DATABASE IF EXISTS`` on
  PostgreSQL < 13 where ``WITH (FORCE)`` raises ``SyntaxError``;
* :func:`cloned_database` — context manager wrapping ensure + clone +
  ``try/finally`` cleanup.

For file-backed SQLite URLs the same helpers maintain a sibling template file
and copy it with :func:`shutil.copy2` (removing the clone and its sidecars on
cleanup), so dual-dialect suites share one code path. In-memory SQLite and
other non-PostgreSQL URLs are clean no-ops.

All identifiers are validated against ``^[a-z_][a-z0-9_]{0,62}$`` and rendered
with ``psycopg2.sql.Identifier``; no identifier is ever interpolated into SQL.
Imports nothing from the framework configuration layer so it is safe to use
before the settings snapshot is taken.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlunsplit

from sandloom.core.migrations.pg_sync import errors, psycopg2, sql
from sandloom.core.testing.workers import sqlite_file
from sandloom.core.url_split import split_url

DEFAULT_PREFIX = "sandloom_tpl"
CONNECT_TIMEOUT = 5
_FINGERPRINT_LEN = 12
_MAX_IDENT_LEN = 63
_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
_SQLITE_SIDECARS = ("-wal", "-shm", "-journal")


def validate_identifier(name: str) -> str:
    """Validate ``name`` as a safe lowercase PostgreSQL identifier (<= 63 chars).

    Raises :class:`ValueError` for empty names, uppercase letters, whitespace,
    punctuation, leading digits, non-ASCII characters, or lengths over 63.
    """
    if not _IDENT_RE.fullmatch(name):
        raise ValueError(
            f"invalid database identifier {name!r}: expected lowercase ASCII "
            "letters, digits, or underscores, starting with a letter or "
            f"underscore, at most {_MAX_IDENT_LEN} characters"
        )
    return name


def is_postgres_url(url: str) -> bool:
    """``True`` if ``url`` uses a PostgreSQL scheme."""
    if not url:
        return False
    scheme = split_url(url).scheme.lower()
    return scheme == "postgres" or scheme.startswith("postgresql")


def template_database_name(prefix: str, schema_key: str) -> str:
    """Deterministic identifier for ``(prefix, schema_key)`` (<= 63 chars).

    Hashes the full ``(prefix, schema_key)`` pair with SHA-256 and appends a
    short hex fingerprint to ``prefix`` (truncating the prefix stem if needed
    so the result always fits PostgreSQL's 63-character identifier limit).
    """
    valid_prefix = validate_identifier(prefix)
    digest = hashlib.sha256(f"{valid_prefix}\0{schema_key}".encode()).hexdigest()[
        :_FINGERPRINT_LEN
    ]
    max_stem = _MAX_IDENT_LEN - 1 - _FINGERPRINT_LEN
    stem = valid_prefix[:max_stem].rstrip("_") or "tpl"
    return validate_identifier(f"{stem}_{digest}")


def _fresh_clone_name(prefix: str) -> str:
    valid_prefix = validate_identifier(prefix)
    suffix = uuid.uuid4().hex[:_FINGERPRINT_LEN]
    max_stem = _MAX_IDENT_LEN - 1 - _FINGERPRINT_LEN
    stem = valid_prefix[:max_stem].rstrip("_") or "clone"
    return validate_identifier(f"{stem}_{suffix}")


def _advisory_lock_key(name: str) -> int:
    digest = hashlib.sha256(name.encode()).digest()
    return int.from_bytes(digest[:8], byteorder="big", signed=True)


def _admin_dsn(url: str, database: str = "postgres") -> str:
    parts = split_url(url)
    return urlunsplit(
        parts._replace(scheme="postgresql", path=f"/{database}", query="")
    )


def _with_pg_database(url: str, database: str) -> str:
    parts = split_url(url)
    return urlunsplit(parts._replace(path=f"/{database}"))


def _with_sqlite_file(url: str, file: Path) -> str:
    parts = split_url(url)
    query = f"?{parts.query}" if parts.query else ""
    return f"{parts.scheme}://{parts.netloc}/{file}{query}"


def _sqlite_paths(main_file: Path) -> tuple[Path, ...]:
    return (
        main_file,
        *(main_file.with_name(f"{main_file.name}{ext}") for ext in _SQLITE_SIDECARS),
    )


def _connect_admin(base_url: str, *, connect_timeout: int) -> Any:
    conn = psycopg2.connect(_admin_dsn(base_url), connect_timeout=connect_timeout)
    conn.autocommit = True
    return conn


def _database_exists(cur: Any, db_name: str) -> bool:
    cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (db_name,))
    return cur.fetchone() is not None


def _terminate_backends(cur: Any, db_name: str) -> None:
    cur.execute(
        "SELECT pg_terminate_backend(pid) "
        "FROM pg_stat_activity "
        "WHERE datname = %s AND pid <> pg_backend_pid()",
        (db_name,),
    )


def _terminate_backends_if_any(cur: Any, db_name: str) -> None:
    cur.execute(
        "SELECT 1 FROM pg_stat_activity "
        "WHERE datname = %s AND pid <> pg_backend_pid() LIMIT 1",
        (db_name,),
    )
    if cur.fetchone() is not None:
        _terminate_backends(cur, db_name)


def _create_empty_database(cur: Any, db_name: str) -> bool:
    try:
        cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db_name)))
        return True
    except errors.DuplicateDatabase:
        return False


def _drop_database_on_cursor(cur: Any, db_name: str) -> None:
    ident = sql.Identifier(db_name)
    try:
        cur.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(ident))
    except errors.SyntaxError:
        _terminate_backends(cur, db_name)
        cur.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(ident))


def _ensure_sqlite_template(
    base_url: str,
    base_file: Path,
    template_name: str,
    init_fn: Callable[[str], None],
) -> str:
    suffix = base_file.suffix or ".db"
    template_path = base_file.parent / f"{template_name}{suffix}"
    if template_path.exists():
        return template_name
    base_file.parent.mkdir(parents=True, exist_ok=True)
    fd, raw_tmp = tempfile.mkstemp(
        prefix=f".{template_name}_",
        suffix=suffix,
        dir=base_file.parent,
    )
    os.close(fd)
    tmp_path = Path(raw_tmp)
    try:
        init_fn(_with_sqlite_file(base_url, tmp_path))
        if not template_path.exists():
            os.replace(tmp_path, template_path)
    finally:
        for candidate in _sqlite_paths(tmp_path):
            candidate.unlink(missing_ok=True)
    return template_name


def ensure_template_database(
    base_url: str,
    *,
    schema_key: str,
    init_fn: Callable[[str], None],
    prefix: str = DEFAULT_PREFIX,
    connect_timeout: int = CONNECT_TIMEOUT,
) -> str:
    """Ensure the template database for ``(prefix, schema_key)`` exists.

    On PostgreSQL, acquires a session-level advisory lock, skips creation if
    the template already exists (or if a racing builder raises
    ``DuplicateDatabase``), runs ``init_fn(template_url)``, drops the template
    if ``init_fn`` raises, and terminates any leftover backends attached to it.

    On file-backed SQLite, builds a sibling template file atomically via a
    temporary file and :func:`os.replace`. On in-memory SQLite or other
    non-PostgreSQL URLs, returns the derived identifier without touching any
    database.
    """
    template_name = template_database_name(prefix, schema_key)
    if not is_postgres_url(base_url):
        file = sqlite_file(base_url) if base_url else None
        if file is not None:
            return _ensure_sqlite_template(base_url, file, template_name, init_fn)
        return template_name

    lock_key = _advisory_lock_key(template_name)
    conn = _connect_admin(base_url, connect_timeout=connect_timeout)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_lock(%s)", (lock_key,))
            try:
                if _database_exists(cur, template_name):
                    return template_name
                if not _create_empty_database(cur, template_name):
                    return template_name
                try:
                    init_fn(_with_pg_database(base_url, template_name))
                except BaseException:
                    _drop_database_on_cursor(cur, template_name)
                    raise
                _terminate_backends_if_any(cur, template_name)
            finally:
                with suppress(psycopg2.Error):
                    cur.execute("SELECT pg_advisory_unlock(%s)", (lock_key,))
    finally:
        conn.close()
    return template_name


def clone_from_template(
    base_url: str,
    template_name: str,
    clone_name: str,
    *,
    connect_timeout: int = CONNECT_TIMEOUT,
) -> str:
    """Clone ``template_name`` into ``clone_name`` and return the clone's URL.

    On PostgreSQL, runs ``CREATE DATABASE <clone> TEMPLATE <template>``. If
    PostgreSQL reports ``ObjectInUse``, terminates backends on ``template_name``
    and retries once. On file-backed SQLite, copies the sibling template file
    with :func:`shutil.copy2`. Other URLs are returned unchanged.
    """
    if not is_postgres_url(base_url):
        file = sqlite_file(base_url) if base_url else None
        if file is None:
            return base_url
        tpl = validate_identifier(template_name)
        dst = validate_identifier(clone_name)
        suffix = file.suffix or ".db"
        template_path = file.parent / f"{tpl}{suffix}"
        clone_path = file.parent / f"{dst}{suffix}"
        clone_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(template_path, clone_path)
        return _with_sqlite_file(base_url, clone_path)

    tpl = validate_identifier(template_name)
    dst = validate_identifier(clone_name)
    stmt = sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
        sql.Identifier(dst),
        sql.Identifier(tpl),
    )
    conn = _connect_admin(base_url, connect_timeout=connect_timeout)
    try:
        with conn.cursor() as cur:
            try:
                cur.execute(stmt)
            except errors.ObjectInUse:
                _terminate_backends(cur, tpl)
                cur.execute(stmt)
    finally:
        conn.close()
    return _with_pg_database(base_url, dst)


def drop_database_safe(
    base_url: str,
    db_name: str,
    *,
    connect_timeout: int = CONNECT_TIMEOUT,
) -> bool:
    """Drop ``db_name`` safely.

    On PostgreSQL, uses ``DROP DATABASE IF EXISTS <db> WITH (FORCE)`` and
    falls back to terminating backends followed by ``DROP DATABASE IF EXISTS``
    if PostgreSQL < 13 rejects ``WITH (FORCE)`` with ``SyntaxError``.

    On file-backed SQLite, removes the sibling file and any ``-wal`` / ``-shm``
    / ``-journal`` sidecars, returning whether the main file existed. Other
    URLs return ``False``.
    """
    if not is_postgres_url(base_url):
        file = sqlite_file(base_url) if base_url else None
        if file is None:
            return False
        dst = validate_identifier(db_name)
        suffix = file.suffix or ".db"
        target = file.parent / f"{dst}{suffix}"
        existed = target.exists()
        for candidate in _sqlite_paths(target):
            candidate.unlink(missing_ok=True)
        return existed

    dst = validate_identifier(db_name)
    conn = _connect_admin(base_url, connect_timeout=connect_timeout)
    try:
        with conn.cursor() as cur:
            _drop_database_on_cursor(cur, dst)
    finally:
        conn.close()
    return True


@contextmanager
def cloned_database(
    base_url: str,
    *,
    schema_key: str,
    init_fn: Callable[[str], None],
    prefix: str = DEFAULT_PREFIX,
    clone_name: str | None = None,
    connect_timeout: int = CONNECT_TIMEOUT,
) -> Iterator[str]:
    """Yield a clean database cloned from ``(prefix, schema_key)``, then drop it.

    For in-memory SQLite or other non-PostgreSQL URLs, yields ``base_url``
    unchanged without creating or dropping any database.
    """
    if not is_postgres_url(base_url) and (
        not base_url or sqlite_file(base_url) is None
    ):
        yield base_url
        return

    dst = (
        validate_identifier(clone_name)
        if clone_name is not None
        else _fresh_clone_name(prefix)
    )
    template_name = ensure_template_database(
        base_url,
        schema_key=schema_key,
        init_fn=init_fn,
        prefix=prefix,
        connect_timeout=connect_timeout,
    )
    clone_url = clone_from_template(
        base_url,
        template_name,
        dst,
        connect_timeout=connect_timeout,
    )
    try:
        yield clone_url
    finally:
        drop_database_safe(base_url, dst, connect_timeout=connect_timeout)


__all__ = [
    "CONNECT_TIMEOUT",
    "DEFAULT_PREFIX",
    "clone_from_template",
    "cloned_database",
    "drop_database_safe",
    "ensure_template_database",
    "is_postgres_url",
    "template_database_name",
    "validate_identifier",
]
