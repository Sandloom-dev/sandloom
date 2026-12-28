"""The authoring steps of ``sandloom test`` and ``sandloom generate`` build the
checkout's own composition with no ``SANDLOOM_COMPOSITION_ROOT`` set.

The kernel selects no driver; an INFRA that names only urls (this checkout's
``.env.test``) refuses on the lean ``sandloom.main``. The repository's
``[tool.sandloom] composition-root`` (``pyproject.toml``) names the standard
composition for the steps that build the application (the generated files, the
schema and deploy checks). The pytest suites never read it: ``conftest.py``
picks their root.

Lane: the integration suite (``tests/integration``, batteries installed).
"""

from __future__ import annotations

import json
import os
import select
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from sandloom.core.cli import run_tests

_ROOT = Path(__file__).resolve().parents[2]

_FORK_SERVER_SCRIPT = """\
import json
import os
import sys
import tempfile
import traceback

import alembic
import anyio
import argon2
import asyncio
import celery
import click
import cryptography
import cryptography.hazmat.primitives.asymmetric.ed25519
import cryptography.hazmat.primitives.asymmetric.rsa
import cryptography.hazmat.primitives.serialization
import fastapi
import fastapi.dependencies
import fastapi.routing
import httpx
import jinja2
import jsonschema
import jwt
import prometheus_client
import pydantic
import pydantic_settings
import pyotp
import redis
import sqlalchemy
import sqlalchemy.dialects.postgresql
import sqlalchemy.dialects.sqlite
import sqlalchemy.ext.asyncio
import sqlalchemy.orm
import starlette
import yaml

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
                sys.argv = ["-c"]
                rc = 0
                try:
                    exec(
                        compile(req["code"], "<string>", "exec"),
                        {"__name__": "__main__"},
                    )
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
    """Run ``python -c <code>`` in a fresh forked OS process with heavy
    third-party packages pre-imported once per module.

    No ``sandloom`` module is imported in the server process, so every child
    still builds ``Settings`` and loads the composition from scratch against
    its own ``os.environ``.
    """

    def __init__(self, cwd: Path, stderr_file: Any) -> None:
        self._stderr = stderr_file
        env = {"PATH": os.environ.get("PATH", "")}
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
        self, code: str, env: dict[str, str], cwd: Path, timeout: float = 240
    ) -> subprocess.CompletedProcess[str]:
        assert self._proc.stdin is not None and self._proc.stdout is not None
        req = {"code": code, "env": env, "cwd": str(cwd)}
        self._proc.stdin.write(json.dumps(req) + "\n")
        self._proc.stdin.flush()
        ready, _, _ = select.select([self._proc.stdout], [], [], timeout)
        if not ready:
            self.close(kill=True)
            raise subprocess.TimeoutExpired([sys.executable, "-c", code], timeout)
        line = self._proc.stdout.readline()
        if not line:
            self._stderr.seek(0)
            err = self._stderr.read().decode("utf-8", errors="replace")
            self.close(kill=True)
            raise RuntimeError(f"fork runner exited unexpectedly:\n{err}")
        resp = json.loads(line)
        return subprocess.CompletedProcess(
            [sys.executable, "-c", code],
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


def _child(
    code: str,
    tmp_path: Path,
    *,
    composition_root: str | None,
    runner: _ForkRunner | None = None,
) -> subprocess.CompletedProcess[str]:
    """``code`` in a clean child process run from the checkout root: a driverless
    INFRA, no ``.env`` and ``composition_root`` (``None``: no selection at all)."""
    env = {
        "PATH": os.environ.get("PATH", ""),
        "ENVIRONMENT": "dev",
        "SANDLOOM_SERVICE_NAME": "authoring-composition",
        "DATABASE_URL": f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
        "JWT_SECRET": "authoring-composition-test-secret-0123456789abcdef0123",
        "INFRA": json.dumps({"cache": {"default": {"url": "redis://127.0.0.1:1/0"}}}),
    }
    if composition_root is not None:
        env["SANDLOOM_COMPOSITION_ROOT"] = composition_root
    if runner is not None:
        return runner.run(code, env, _ROOT)
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=240,
    )


_GENERATE = (
    "from sandloom.core.cli.generated import main; raise SystemExit(main(['--check']))"
)
_STATIC = (
    "from sandloom.core.testing.static_checks import main; "
    "raise SystemExit(main(['--root', '.']))"
)
_CONTRACTS = (
    "from sandloom.core.cli.contracts import main; "
    "raise SystemExit(main(['snapshot', '--check']))"
)
_ROUTES = (
    "from sandloom.core.cli.routes import main; "
    "raise SystemExit(main(['snapshot', '--check']))"
)
# Fails before it reads or writes a file: the standard composition has no console
# module, so the build is proven by the refusal that names the missing declaration.
_ADMIN_EXPORT = (
    "from sandloom.core.cli.admin import main; "
    "raise SystemExit(main(['export', '--output', 'probe-manifest.json', '--check']))"
)
# Scope the static rule pass to one fast rule: this file verifies that
# ``check --boot`` selects the project's default composition root (full
# manifest rule coverage runs in ``test_static_cli_check_bundled_manifest.py``
# and ``test_archcheck_library_installed_modules.py``).
_CHECK_BOOT = (
    "from sandloom.core.cli.check import main; "
    "raise SystemExit(main(['--only', 'cursor-listener', '--boot']))"
)
_MIGRATE_DRIFT = (
    "from sandloom.core.cli.migrate import main; raise SystemExit(main(['drift']))"
)


@pytest.mark.subprocess_probe
@pytest.mark.parametrize(
    ("code", "returncode", "ok_line"),
    [
        (_GENERATE, 0, "generated files up to date"),
        (_STATIC, 0, "schema & deploy: OK"),
        (_CONTRACTS, 0, "contract snapshots up to date"),
        (_ROUTES, 0, "route snapshots up to date"),
        (_ADMIN_EXPORT, 1, "no composed module declares a generated file"),
        (_CHECK_BOOT, 0, "boot clean"),
    ],
    ids=[
        "generated files",
        "schema & deploy",
        "contract snapshots",
        "route snapshots",
        "admin export",
        "check --boot",
    ],
)
def test_the_authoring_step_builds_the_standard_composition_by_default(
    tmp_path: Path,
    code: str,
    returncode: int,
    ok_line: str,
    _runner: _ForkRunner | None,
) -> None:
    run = _child(code, tmp_path, composition_root=None, runner=_runner)
    assert run.returncode == returncode, run.stdout + run.stderr
    assert ok_line in run.stdout + run.stderr
    assert "needs a 'driver'" not in run.stdout + run.stderr


@pytest.mark.subprocess_probe
def test_migrate_does_not_read_the_project_default(
    tmp_path: Path, _runner: _ForkRunner | None
) -> None:
    """``sandloom migrate`` names the app the deploy runs, in the variable only:
    with the key present and the variable unset it builds the lean root and
    refuses the driverless INFRA, as it did before the key existed."""
    run = _child(_MIGRATE_DRIFT, tmp_path, composition_root=None, runner=_runner)
    assert run.returncode == 1, run.stdout + run.stderr
    assert "INFRA['cache']['default'] needs a 'driver'" in run.stdout + run.stderr


def _drift_step() -> run_tests.Step:
    steps = run_tests.plan(
        _ROOT,
        None,
        full=False,
        gates=True,
        workers="1",
        ci=False,
        xdist=False,
        shuffle_seed=None,
    )
    return next(step for step in steps if step.name == "migration drift")


def test_sandloom_test_hands_the_drift_step_the_root_the_other_steps_build(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """migrate reads the variable only, so the step sets it: the project default
    when nothing selects a root, and the selected one when something does."""
    from sandloom.core.composition import COMPOSITION_ROOT_ENV
    from sandloom.core.config.settings import settings

    step = _drift_step()
    assert step.resolve_env is not None
    monkeypatch.delenv(COMPOSITION_ROOT_ENV, raising=False)
    monkeypatch.setattr(settings, "sandloom_composition_root", None)
    assert step.resolve_env() == {COMPOSITION_ROOT_ENV: "sandloom_standard.main"}
    monkeypatch.setenv(COMPOSITION_ROOT_ENV, "probe.asgi")
    assert step.resolve_env() == {COMPOSITION_ROOT_ENV: "probe.asgi"}


@pytest.mark.subprocess_probe
def test_an_explicit_root_still_beats_the_project_default(
    tmp_path: Path, _runner: _ForkRunner | None
) -> None:
    """Bite: were the project default to win over the env selection, the lean
    root named here would not be built and the driverless INFRA would pass."""
    run = _child(_GENERATE, tmp_path, composition_root="sandloom.main", runner=_runner)
    assert run.returncode == 2, run.stdout + run.stderr
    assert "INFRA['cache']['default'] needs a 'driver'" in run.stdout
