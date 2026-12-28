"""The ``sandloom.core.testing`` pytest plugin, exercised in throwaway projects.

Each case runs a real ``pytest`` invocation on a tiny project that activates
the plugin the way an application does (``-p sandloom.core.testing.plugin`` in its
addopts), so plugin ordering (``.env.test`` before any framework import) is
tested for real. On POSIX a module-scoped fork server pre-imports heavy
third-party libraries and ``pytest`` once (zero ``sandloom`` modules in the
parent) and runs each probe in a fresh forked child process. The full DB/HTTP
flow is covered by ``test_project.py::test_generated_project_passes_its_own_tests``.
"""

from __future__ import annotations

import json
import os
import select
import subprocess
import sys
import tempfile
import textwrap
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from sandloom.core.composition import composition_root_name
from sandloom.core.tests._root_support import suite_infra_env

# Every case runs its own pytest process; the full matrix covers these probes.
pytestmark = pytest.mark.subprocess_probe

_PYPROJECT = """\
[tool.pytest.ini_options]
pythonpath = ["."]
addopts = ["-p", "sandloom.core.testing.plugin", "-p", "no:cacheprovider"]
asyncio_mode = "auto"
{root_ini}{extra}
"""

_PROBE_REPORT_PLUGIN = """\
import json
from pathlib import Path

_RESULTS: dict[str, dict[str, object]] = {}


def pytest_runtest_logreport(report):
    entry = _RESULTS.setdefault(report.nodeid, {"phases": {}, "detail": ""})
    entry["phases"][report.when] = report.outcome
    if report.failed and report.longreprtext:
        entry["detail"] = (entry["detail"] + "\\n" + report.longreprtext).strip()


def pytest_sessionfinish(session, exitstatus):
    Path("probe_report.json").write_text(json.dumps(_RESULTS), encoding="utf-8")
"""

_FAKEROOT = """\
class _Core:
    loaded_modules = []

    def get_service(self, name):
        return None


class _State:
    core = _Core()


class _App:
    state = _State()
    dependency_overrides = {}


app = _App()
"""

_FORK_SERVER_SCRIPT = """\
import json
import os
import sys
import tempfile
import traceback

for _mod in (
    "alembic",
    "anyio",
    "argon2",
    "asyncio",
    "celery",
    "click",
    "cryptography",
    "cryptography.hazmat.primitives.asymmetric.ed25519",
    "cryptography.hazmat.primitives.asymmetric.rsa",
    "cryptography.hazmat.primitives.serialization",
    "fastapi",
    "fastapi.dependencies",
    "fastapi.routing",
    "httpx",
    "jinja2",
    "jsonschema",
    "jwt",
    "pluggy",
    "prometheus_client",
    "pydantic",
    "pydantic_settings",
    "pyotp",
    "redis",
    "sqlalchemy",
    "sqlalchemy.dialects.postgresql",
    "sqlalchemy.dialects.sqlite",
    "sqlalchemy.ext.asyncio",
    "sqlalchemy.orm",
    "starlette",
    "yaml",
):
    try:
        __import__(_mod)
    except ImportError:
        pass

import pytest
import pytest_asyncio

assert not any(name == "sandloom" or name.startswith("sandloom.") for name in sys.modules)

proto_in = sys.stdin
proto_out = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
os.dup2(2, 1)

for line in proto_in:
    req = json.loads(line)
    with tempfile.TemporaryFile() as out_f, tempfile.TemporaryFile() as err_f:
        pid = os.fork()
        if pid == 0:
            rc = 1
            try:
                os.dup2(out_f.fileno(), 1)
                os.dup2(err_f.fileno(), 2)
                out_f.close()
                err_f.close()
                os.close(proto_out.fileno())
                os.chdir(req["cwd"])
                os.environ.clear()
                os.environ.update(req["env"])
                sys.argv = ["pytest", *req["args"]]
                try:
                    rc = int(pytest.main(req["args"]))
                except SystemExit as exc:
                    if exc.code is None:
                        rc = 0
                    elif isinstance(exc.code, int):
                        rc = exc.code
                    else:
                        sys.stderr.write(f"{exc.code}\\n")
                        rc = 1
                except BaseException:
                    traceback.print_exc()
                    rc = 1
                finally:
                    sys.stdout.flush()
                    sys.stderr.flush()
            finally:
                os._exit(rc)
        _, status = os.waitpid(pid, 0)
        rc = os.waitstatus_to_exitcode(status)
        out_f.seek(0)
        err_f.seek(0)
        resp = {
            "returncode": rc,
            "stdout": out_f.read().decode("utf-8", errors="replace"),
            "stderr": err_f.read().decode("utf-8", errors="replace"),
        }
        proto_out.write(json.dumps(resp) + "\\n")
"""


class _ForkRunner:
    """Run ``pytest`` in a fresh forked OS process with heavy third-party
    packages and ``pytest`` pre-imported once per module.

    No ``sandloom`` module is imported in the server process, so every child
    still runs ``pytest_load_initial_conftests``, loads ``.env.test``, imports
    the framework, and builds its composition from scratch.
    """

    def __init__(self, cwd: Path, stderr_file: Any) -> None:
        self._stderr = stderr_file
        env = {
            name: os.environ[name]
            for name in ("PATH", "HOME", "SYSTEMROOT", "TMPDIR")
            if name in os.environ
        }
        self._proc = subprocess.Popen(
            [sys.executable, "-c", _FORK_SERVER_SCRIPT],
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self._stderr,
            text=True,
        )

    def run(
        self, root: Path, args: list[str], env: dict[str, str], timeout: float = 120
    ) -> subprocess.CompletedProcess[str]:
        assert self._proc.stdin is not None and self._proc.stdout is not None
        req = {"cwd": str(root), "args": args, "env": env}
        self._proc.stdin.write(json.dumps(req) + "\n")
        self._proc.stdin.flush()
        ready, _, _ = select.select([self._proc.stdout], [], [], timeout)
        if not ready:
            self.close(kill=True)
            raise subprocess.TimeoutExpired(
                [sys.executable, "-m", "pytest", *args], timeout
            )
        line = self._proc.stdout.readline()
        if not line:
            self._stderr.seek(0)
            err = self._stderr.read().decode("utf-8", errors="replace")
            self.close(kill=True)
            raise RuntimeError(f"fork runner exited unexpectedly:\n{err}")
        resp = json.loads(line)
        return subprocess.CompletedProcess(
            [sys.executable, "-m", "pytest", *args],
            resp["returncode"],
            resp["stdout"],
            resp["stderr"],
        )

    def close(self, *, kill: bool = False) -> None:
        try:
            if self._proc.poll() is None:
                if kill:
                    self._proc.kill()
                elif self._proc.stdin is not None:
                    self._proc.stdin.close()
                try:
                    self._proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait(timeout=5)
        finally:
            if self._proc.stdin is not None and not self._proc.stdin.closed:
                self._proc.stdin.close()
            if self._proc.stdout is not None and not self._proc.stdout.closed:
                self._proc.stdout.close()


@pytest.fixture(scope="module")
def _runner(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[_ForkRunner | None]:
    if not hasattr(os, "fork"):
        yield None
        return
    with tempfile.TemporaryFile() as stderr_file:
        runner = _ForkRunner(tmp_path_factory.mktemp("fork_runner"), stderr_file)
        try:
            yield runner
        finally:
            runner.close()


def _project(root: Path, files: dict[str, str], *, extra_ini: str = "") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    # The child has no SANDLOOM_* env: name the root this run composes (the
    # standard one where the batteries are installed) unless the case sets its own.
    root_ini = (
        ""
        if "sandloom_composition_root" in extra_ini
        else f'sandloom_composition_root = "{composition_root_name()}"\n'
    )
    (root / "pyproject.toml").write_text(
        _PYPROJECT.format(root_ini=root_ini, extra=extra_ini)
    )
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(body))
    return root


def _child_env() -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("SANDLOOM_", "PYTEST_", "JWT_"))
        and k not in ("ENVIRONMENT", "INFRA", "CACHE_URL", "BROKER_URL")
    }
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    # A root that selects no driver (kernel-only venv), on the child's own URLs.
    env.update(
        suite_infra_env(
            {
                "DATABASE_URL": "postgresql+asyncpg://u:p@127.0.0.1:1/probe_test",
                "INFRA": _INFRA,
            }
        )
    )
    return env


def _run(
    root: Path, *args: str, runner: _ForkRunner | None = None
) -> subprocess.CompletedProcess[str]:
    env = _child_env()
    argv = ["-q", "-p", "pytest_asyncio.plugin", *args]
    if runner is not None:
        return runner.run(root, argv, env)
    return subprocess.run(
        [sys.executable, "-m", "pytest", *argv],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _assert_child_passed(
    report: dict[str, dict[str, Any]],
    output: str,
    nodeids: tuple[str, ...],
) -> None:
    for nodeid in nodeids:
        entry = report.get(nodeid)
        assert entry is not None, f"missing child test {nodeid!r}:\n{output}"
        phases = entry["phases"]
        detail = entry.get("detail") or output
        assert phases.get("setup") == "passed", f"{nodeid} setup failed:\n{detail}"
        assert phases.get("call") == "passed", f"{nodeid} failed:\n{detail}"
        assert phases.get("teardown") == "passed", (
            f"{nodeid} teardown failed:\n{detail}"
        )


def test_missing_env_test_is_a_clear_usage_error(
    tmp_path: Path, _runner: _ForkRunner | None
) -> None:
    root = _project(tmp_path / "app", {"test_x.py": "def test_x(): pass\n"})
    proc = _run(root, runner=_runner)
    assert proc.returncode == pytest.ExitCode.USAGE_ERROR, proc.stdout + proc.stderr
    assert "no .env.test found" in proc.stdout + proc.stderr


_PROBE_INFRA = json.dumps(
    {
        "cache": {"default": {"url": "redis://127.0.0.1:1/0"}},
        "taskqueue": {"default": {"broker": "redis://127.0.0.1:1/1"}},
    }
)
# The file's INFRA wins over the child's environment (``load_test_env`` loads it
# with override): where the root selects no driver (kernel-only venv) the file
# itself names the drivers; with the standard root it is the urls alone.
_INFRA = suite_infra_env(
    {
        "DATABASE_URL": "postgresql+asyncpg://u:p@127.0.0.1:1/probe_test",
        "INFRA": _PROBE_INFRA,
    }
).get("INFRA", _PROBE_INFRA)
_URLS = (
    f"DATABASE_URL=postgresql+asyncpg://u:p@127.0.0.1:1/probe_test\nINFRA='{_INFRA}'\n"
)
_ENV_TEST = (
    "ENVIRONMENT=test\nJWT_SECRET=plugin_probe_secret_value_long_enough_0123\n" + _URLS
)


@pytest.fixture(scope="module")
def _shared_env_probe(
    tmp_path_factory: pytest.TempPathFactory, _runner: _ForkRunner | None
) -> tuple[subprocess.CompletedProcess[str], dict[str, dict[str, Any]]]:
    """Run the two probes that share ``_ENV_TEST`` and the real composition root
    in one fresh pytest invocation so the framework and app load once."""
    root = _project(
        tmp_path_factory.mktemp("plugin_shared") / "app",
        {
            ".env.test": _ENV_TEST,
            "probe_report.py": _PROBE_REPORT_PLUGIN,
            "effects/conftest.py": """
                import pytest_asyncio
                from sqlalchemy.ext.asyncio import AsyncSession

                @pytest_asyncio.fixture
                async def db():
                    async with AsyncSession() as session:
                        yield session
            """,
            "effects/test_effects.py": """
                import pytest
                from sandloom.core.di import record_audit

                @pytest.mark.asyncio
                async def test_effect(db_uow):
                    record_audit("probe.updated", resource_type="probe")
                    # pending plain rows of the UoW (effect_rows), not ORM objects
                    rows = db_uow.sync_session.info["sandloom_effect_rows"]
                    assert [row.action for row in rows] == ["probe.updated"]
            """,
            # A conftest importing settings at import time must already see it.
            "headers/conftest.py": """
                from sandloom.core.config.settings import settings

                assert settings.jwt_secret.startswith("plugin_probe"), "late env"
            """,
            "headers/pkg/__init__.py": "",
            "headers/pkg/tests/__init__.py": "",
            "headers/pkg/tests/test_headers.py": """
                import uuid

                from sandloom.core.auth.tokens import decode_token
                from sandloom.core.testing import make_user_headers


                def test_make_headers_fixture(make_headers, user_headers):
                    uid, tid = uuid.uuid4(), uuid.uuid4()
                    got_uid, headers = make_headers(uid, tid, roles=["admin"])
                    assert got_uid == uid
                    token = headers["Authorization"].removeprefix("Bearer ")
                    claims = decode_token(token)
                    assert claims["sub"] == str(uid)
                    assert claims["token_type"] == "access"
                    assert claims["tenant_id"] == str(tid)
                    assert claims["tenant_ids"] == [str(tid)]
                    assert claims["email_verified"] is True
                    assert claims["email"].endswith("@example.com")
                    assert claims["roles"] == ["admin"]
                    assert "iat" in claims
                    assert user_headers["Authorization"].startswith("Bearer ")


                def test_plain_helper_without_tenant():
                    _, headers = make_user_headers(tenant=False, email=None)
                    token = headers["Authorization"].removeprefix("Bearer ")
                    claims = decode_token(token)
                    assert "tenant_id" not in claims and "email" not in claims
            """,
        },
    )
    proc = _run(root, "-p", "probe_report", runner=_runner)
    report_path = root / "probe_report.json"
    report = (
        json.loads(report_path.read_text(encoding="utf-8"))
        if report_path.is_file()
        else {}
    )
    return proc, report


def test_plugin_exposes_db_uow_and_binds_service_effects(
    _shared_env_probe: tuple[
        subprocess.CompletedProcess[str], dict[str, dict[str, Any]]
    ],
) -> None:
    proc, report = _shared_env_probe
    output = proc.stdout + proc.stderr
    _assert_child_passed(report, output, ("effects/test_effects.py::test_effect",))


def test_env_test_is_loaded_before_any_conftest_imports_settings(
    _shared_env_probe: tuple[
        subprocess.CompletedProcess[str], dict[str, dict[str, Any]]
    ],
) -> None:
    proc, report = _shared_env_probe
    output = proc.stdout + proc.stderr
    _assert_child_passed(
        report,
        output,
        (
            "headers/pkg/tests/test_headers.py::test_make_headers_fixture",
            "headers/pkg/tests/test_headers.py::test_plain_helper_without_tenant",
        ),
    )


def test_env_test_is_found_walking_up(
    tmp_path: Path, _runner: _ForkRunner | None
) -> None:
    (tmp_path / ".env.test").write_text(_ENV_TEST)
    root = _project(
        tmp_path / "nested" / "app",
        {
            "fakeroot.py": _FAKEROOT,
            "test_env.py": """
                import os

                def test_env():
                    assert os.environ["JWT_SECRET"].startswith("plugin_probe")
            """,
        },
        extra_ini='sandloom_composition_root = "fakeroot"',
    )
    proc = _run(root, runner=_runner)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_composition_root_ini_option(
    tmp_path: Path, _runner: _ForkRunner | None
) -> None:
    root = _project(
        tmp_path / "app",
        {
            ".env.test": _ENV_TEST,
            "fakeroot.py": _FAKEROOT,
            "test_app.py": """
                import fakeroot


                def test_app(sandloom_app):
                    assert sandloom_app is fakeroot.app
            """,
        },
        extra_ini='sandloom_composition_root = "fakeroot"',
    )
    proc = _run(root, runner=_runner)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_refuses_a_non_test_database(
    tmp_path: Path, _runner: _ForkRunner | None
) -> None:
    root = _project(
        tmp_path / "app",
        {
            ".env.test": (
                "ENVIRONMENT=dev\n"
                "JWT_SECRET=plugin_probe_secret_value_long_enough_0123\n"
                "DATABASE_URL=postgresql+asyncpg://u:p@127.0.0.1:1/production\n"
                f"INFRA='{_INFRA}'\n"
            ),
            "fakeroot.py": _FAKEROOT,
            "test_db.py": """
                def test_db(db):
                    pass
            """,
        },
        extra_ini='sandloom_composition_root = "fakeroot"',
    )
    proc = _run(root, runner=_runner)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "Refusing to reset tables on database 'production'" in proc.stdout
