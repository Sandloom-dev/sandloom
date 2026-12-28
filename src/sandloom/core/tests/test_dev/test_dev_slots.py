"""Test-run slots (``sandloom.core.testing.slots``) and ``.env.test.local``.

Two test runs in one checkout never share a database or Redis indexes: the
second takes slot 2. Real PostgreSQL / Redis: the test server of this run.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest import mock
from urllib.parse import urlsplit, urlunsplit

import pytest

from sandloom.core.cli import run_tests
from sandloom.core.testing import env as test_env
from sandloom.core.testing import ownership, slots, workers

BACKEND = Path(__file__).resolve().parents[5]


def _test_url(var: str) -> str:
    values = workers.worker_env_values(BACKEND / ".env.test")
    return os.environ.get(var) or values.get(var) or ""


def _plain(url: str, name: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(parts._replace(scheme="postgresql", path=f"/{name}", query=""))


@pytest.fixture
def checkout(tmp_path: Path) -> Iterator[tuple[Path, str]]:
    """A checkout whose ``.env.test.local`` names this server's test database
    ``sandloom_test_slots_<random>`` (its slot copies dropped afterwards).

    It names no Redis: a slot of the checkout claims a database only. The slots
    that also claim Redis indexes are tested by ``sandloom-redis``
    (``packages/sandloom-redis/tests/test_testing_slots.py``).
    """
    psycopg2 = pytest.importorskip("psycopg2")
    base = _test_url("DATABASE_URL")
    if not base.startswith("postgresql"):
        pytest.skip("PostgreSQL test URL not configured")
    name = f"sandloom_test_slots_{uuid.uuid4().hex[:8]}"
    root = tmp_path / "app"
    root.mkdir()
    (root / ".git").mkdir()
    (root / ".env.test").write_text("ENVIRONMENT=test\n")
    database = urlunsplit(urlsplit(base)._replace(path="/" + name))
    (root / ".env.test.local").write_text(f"SANDLOOM_TEST_DATABASE_URL={database}\n")
    yield root, name
    admin = psycopg2.connect(_plain(base, "postgres"), connect_timeout=5)
    admin.autocommit = True
    with admin.cursor() as cur:
        for suffix in ("", "_2", "_3"):
            cur.execute(f'DROP DATABASE IF EXISTS "{name}{suffix}" WITH (FORCE)')
    admin.close()


def _clean_env(home: Path) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("SANDLOOM_TEST_") and k not in {"CI", "PYTEST_XDIST_WORKER"}
    }
    env["SANDLOOM_HOME"] = str(home)
    return env


_HOLDER = textwrap.dedent(
    """
    import json, sys, time
    from pathlib import Path
    from sandloom.core.testing import slots
    slot = slots.acquire_test_slot([Path(sys.argv[1])], cwd=Path(sys.argv[1]))
    print(json.dumps({"number": slot.number, "db": slot.database_url,
                      "owner": slot.owner, "redis": slot.family_urls}), flush=True)
    time.sleep(60)
    """
)


@pytest.mark.parametrize(
    "extra",
    [
        {"CI": "true", "SANDLOOM_TEST_DATABASE_URL": "postgresql://ci/sandloom_test"},
        {"SANDLOOM_TEST_DATABASE_URL": "postgresql+asyncpg://u:p@h/sandloom_test_x"},
        {"SANDLOOM_TEST_OWNER": "me"},
        {"PYTEST_XDIST_WORKER": "gw0"},
        {slots.SLOT_HELD_ENV: str(os.getpid())},
    ],
    ids=[
        "ci-provided-url",
        "explicit-url",
        "explicit-owner",
        "xdist-worker",
        "held-by-parent",
    ],
)
def test_no_slot_for_ci_explicit_overrides_or_a_held_slot(
    tmp_path: Path, extra: dict[str, str]
) -> None:
    root = tmp_path / "app"
    root.mkdir()
    (root / ".env.test").write_text("ENVIRONMENT=test\n")
    (root / ".env.test.local").write_text(
        "SANDLOOM_TEST_DATABASE_URL=postgresql+asyncpg://u:p@127.0.0.1:1/x\n"
    )
    env = {**_clean_env(tmp_path / "home"), **extra}
    before = dict(env)
    assert slots.acquire_test_slot([root], env, announce=False) is None
    assert env == before


def test_no_slot_without_env_test_local(tmp_path: Path) -> None:
    (tmp_path / ".env.test").write_text("ENVIRONMENT=test\n")
    env = _clean_env(tmp_path / "home")
    assert slots.acquire_test_slot([tmp_path], env, announce=False) is None


def test_slot_names() -> None:
    base = "postgresql+asyncpg://u:p@127.0.0.1:5/sandloom_test_abc"
    assert slots.slot_database_url(base, 1) == base
    assert slots.slot_database_url(base, 3).endswith("/sandloom_test_abc_3")
    assert slots.slot_owner("m1", Path("/w/app"), 2) == "m1:/w/app#2"
    key = slots.slot_key("m1", Path("/w/app"))
    assert -(2**31) <= key < 2**31 and key == slots.slot_key("m1", Path("/w/app"))
    assert key != slots.slot_key("m2", Path("/w/app"))


# --------------------------------------------------------------------------- #
# .env.test.local loading
# --------------------------------------------------------------------------- #


def _load(start: Path, **exported: str) -> dict[str, str]:
    with mock.patch.dict(os.environ, clear=False):
        for key in list(os.environ):
            if key.startswith("SANDLOOM_TEST_") or key in {
                "PYTEST_XDIST_WORKER",
                "INFRA",
            }:
                del os.environ[key]
        os.environ.update(exported)
        test_env.load_test_env([start], create_database=False)
        return dict(os.environ)


def test_env_test_local_is_loaded_beside_env_test_without_overriding(
    tmp_path: Path,
) -> None:
    infra = {"cache": {"default": {"driver": "redis", "url": "redis://file:6379/15"}}}
    (tmp_path / ".env.test").write_text(
        f"ENVIRONMENT=test\nINFRA='{json.dumps(infra)}'\n"
    )
    (tmp_path / ".env.test.local").write_text(
        "SANDLOOM_TEST_CACHE_URL=redis://127.0.0.1:24004/15\n"
    )

    def cache_url(env: dict[str, str]) -> str:
        return str(json.loads(env["INFRA"])["cache"]["default"]["url"])

    loaded = _load(tmp_path)
    assert loaded["SANDLOOM_TEST_CACHE_URL"] == "redis://127.0.0.1:24004/15"
    # the override replaces the url the INFRA of .env.test declares
    assert cache_url(loaded) == "redis://127.0.0.1:24004/15"
    assert "CACHE_URL" not in loaded
    exported = _load(tmp_path, SANDLOOM_TEST_CACHE_URL="redis://127.0.0.1:1/3")
    assert exported["SANDLOOM_TEST_CACHE_URL"] == "redis://127.0.0.1:1/3"
    assert cache_url(exported) == "redis://127.0.0.1:1/3"


def test_a_nested_worktree_never_reads_the_outer_env_test_local(
    tmp_path: Path,
) -> None:
    (tmp_path / ".env.test").write_text("ENVIRONMENT=test\n")
    (tmp_path / ".env.test.local").write_text(
        "SANDLOOM_TEST_CACHE_URL=redis://127.0.0.1:24004/15\n"
    )
    inner = tmp_path / ".claude" / "worktrees" / "wt"
    inner.mkdir(parents=True)
    (inner / ".env.test").write_text("ENVIRONMENT=test\n")
    assert "SANDLOOM_TEST_CACHE_URL" not in _load(inner)


def test_sandloom_test_takes_the_slot_before_loading_the_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env.test").write_text("ENVIRONMENT=test\n")
    calls: list[str] = []
    monkeypatch.setattr(
        run_tests, "acquire_test_slot", lambda starts: calls.append("slot")
    )
    monkeypatch.setattr(
        run_tests, "load_test_env", lambda starts: calls.append("env") or tmp_path
    )
    run_tests.load_project_test_env(tmp_path)
    assert calls == ["slot", "env"]


def test_the_default_owner_carries_the_machine_id(tmp_path: Path) -> None:
    env = {"SANDLOOM_HOME": str(tmp_path / "home")}
    (tmp_path / "wt" / ".git").mkdir(parents=True)
    owner = ownership.current_owner(env, cwd=tmp_path / "wt")
    machine, _, path = owner.partition(":")
    assert len(machine) == 12 and path == str((tmp_path / "wt").resolve())


def test_ci_alone_still_takes_a_slot(
    checkout: tuple[Path, str], tmp_path: Path
) -> None:
    """Agent harnesses export CI=1 on a developer machine: the slot still
    applies (a CI job that provides its services sets SANDLOOM_TEST_*)."""
    root, name = checkout
    env = {**_clean_env(tmp_path / "home"), "CI": "1"}
    slot = slots.acquire_test_slot([root], env, cwd=root, announce=False)
    assert slot is not None
    try:
        assert slot.number == 1
        assert env["SANDLOOM_TEST_DATABASE_URL"].endswith(f"/{name}")
    finally:
        slot.release()


def test_exhausted_slots_name_their_holders(
    checkout: tuple[Path, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = checkout
    env = _clean_env(tmp_path / "home")
    holder = subprocess.Popen(
        [sys.executable, "-c", _HOLDER, str(root)],
        env=env,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert json.loads(holder.stdout.readline())["number"] == 1
        monkeypatch.setattr(slots, "MAX_SLOTS", 1)
        with pytest.raises(slots.SlotsExhausted) as refused:
            slots.acquire_test_slot([root], dict(env), cwd=root, announce=False)
        message = str(refused.value)
        assert "\n" not in message
        assert f"slot 1: pid={holder.pid}" in message
        assert "SANDLOOM_TEST_DATABASE_URL" in message
    finally:
        holder.kill()
        holder.wait()


def test_exhausted_slots_are_one_line_in_sandloom_test(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def full(root: Path) -> None:
        raise slots.SlotsExhausted("sandloom testing: all 64 test-run slots ...")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(run_tests, "load_project_test_env", full)
    monkeypatch.setattr(run_tests, "plan", lambda *a, **k: [])
    assert run_tests.main(["--no-gates", "--no-shuffle"]) == 1
    err = capsys.readouterr().err.strip().splitlines()
    assert err[-1] == "error: sandloom testing: all 64 test-run slots ..."


def test_a_lost_slot_connection_is_detected(
    checkout: tuple[Path, str], tmp_path: Path
) -> None:
    root, _ = checkout
    env = _clean_env(tmp_path / "home")
    slot = slots.acquire_test_slot([root], env, cwd=root, announce=False)
    assert slot is not None
    try:
        assert not slots.slot_lost(slot)
        # The server ends the slot's backend (as a restart would).
        psycopg2 = pytest.importorskip("psycopg2")
        backend = slot.connection.get_backend_pid()
        killer = psycopg2.connect(
            _plain(_test_url("DATABASE_URL"), "postgres"), connect_timeout=5
        )
        killer.autocommit = True
        with killer.cursor() as cur:
            cur.execute("SELECT pg_terminate_backend(%s)", (backend,))
        killer.close()
        assert slots.slot_lost(slot)
    finally:
        slot.release()


def test_the_dev_up_hint_needs_a_missing_env_test_local(tmp_path: Path) -> None:
    (tmp_path / ".env.test").write_text("ENVIRONMENT=test\n")
    assert test_env.dev_up_hint([tmp_path]) == test_env.DEV_UP_HINT
    assert "run `uv run sandloom dev up` first" in test_env.DEV_UP_HINT
    (tmp_path / ".env.test.local").write_text("X=1\n")
    assert test_env.dev_up_hint([tmp_path]) is None


def test_an_unreachable_server_without_env_test_local_says_dev_up(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from sandloom.core.testing import session_checks

    (tmp_path / ".env.test").write_text("ENVIRONMENT=test\n")
    config = mock.Mock()
    config.rootpath = tmp_path
    config.invocation_params.args = ()
    session_checks._warn_unreachable(
        config, "postgresql+asyncpg://u:p@127.0.0.1:1/sandloom_test"
    )
    err = capsys.readouterr().err
    assert "127.0.0.1:1 is not reachable" in err
    assert "run `uv run sandloom dev up` first" in err
    (tmp_path / ".env.test.local").write_text("X=1\n")
    session_checks._warn_unreachable(
        config, "postgresql+asyncpg://u:p@127.0.0.1:1/sandloom_test"
    )
    assert capsys.readouterr().err == ""


def test_an_ownership_refusal_without_env_test_local_says_dev_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sandloom.core.testing import session_checks

    (tmp_path / ".env.test").write_text("ENVIRONMENT=test\n")
    config = mock.Mock(spec=["rootpath", "invocation_params", "getoption"])
    config.rootpath = tmp_path
    config.invocation_params.args = ()

    def refuse(target: dict[str, str]) -> None:
        raise ownership.TestResourceOwnershipError("Refusing to reset database 'x'.")

    monkeypatch.setattr(session_checks, "run_values", lambda config: {})
    monkeypatch.setattr(session_checks, "_numprocesses", lambda config: 0)
    monkeypatch.setattr(session_checks.ownership, "claim_test_resources", refuse)
    with pytest.raises(pytest.exit.Exception) as stopped:
        session_checks.check_run_resources(config)
    assert "Refusing to reset database 'x'." in str(stopped.value)
    assert "run `uv run sandloom dev up` first" in str(stopped.value)


def test_the_controller_releases_its_slot_at_exit(
    monkeypatch: pytest.MonkeyPatch, checkout: tuple[Path, str], tmp_path: Path
) -> None:
    """`sandloom test` and a plain pytest controller never call release: the
    slot registers it for process exit."""
    registered: list[Any] = []
    monkeypatch.setattr(slots.atexit, "register", registered.append)
    monkeypatch.setattr(slots, "_held", None)
    root, _ = checkout
    env = _clean_env(tmp_path / "home")
    for key in list(os.environ):
        if key not in env:
            monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    try:
        slot = slots.acquire_test_slot([root], cwd=root, announce=False)
        assert slot is not None
        assert registered == [slots.release_test_slot]
    finally:
        slots.release_test_slot()
        for key in list(os.environ):
            if key not in env:
                os.environ.pop(key, None)
