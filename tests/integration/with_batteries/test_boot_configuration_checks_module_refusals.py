"""The bundled modules' production refusals stop every composed entry point
(moved from the kernel's ``test_boot_configuration_checks.py``, KB-05c).

Identity without ``TWOFA_ENCRYPTION_KEY`` in prod or without ``JWT_SECRET``,
and billing on the fake PSP (implicit or explicit) in prod or on Stripe
without its keys, are raised while the module
registers, so they reach every process that builds the composition: the
app, the Celery worker and beat, ``sandloom migrate`` and the composed
operator CLIs, with the kernel's prefix and the module's reason.
``sandloom config dump --kernel-only`` builds no composition and is not forced to;
the default dump builds it in collect mode and diagnoses the refusal. Real
processes, an empty working directory and an explicit environment; the
harness (entry points, environment) is the kernel's.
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

from sandloom.core.config.common import INVALID_CONFIGURATION
from sandloom.core.signing_keys import generate_private_key, private_pem, public_pem
from sandloom.core.tests.test_boot_configuration_checks import (
    _DEV_BASE,
    _MODULE_BASE,
    COMPOSED_ENTRY_POINTS,
    _cli,
    _env,
    _run,
)

pytestmark = pytest.mark.slow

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
    its own ``os.environ`` and empty working directory.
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
        self, argv: list[str], values: dict[str, Any], cwd: Path, timeout: float = 120
    ) -> subprocess.CompletedProcess[str]:
        if len(argv) != 3 or argv[0] != sys.executable or argv[1] != "-c":
            return _run(argv, values, cwd)
        assert self._proc.stdin is not None and self._proc.stdout is not None
        req = {"code": argv[2], "env": _env(values), "cwd": str(cwd)}
        self._proc.stdin.write(json.dumps(req) + "\n")
        self._proc.stdin.flush()
        ready, _, _ = select.select([self._proc.stdout], [], [], timeout)
        if not ready:
            self.close(kill=True)
            raise subprocess.TimeoutExpired(argv, timeout)
        line = self._proc.stdout.readline()
        if not line:
            self._stderr.seek(0)
            err = self._stderr.read().decode("utf-8", errors="replace")
            self.close(kill=True)
            raise RuntimeError(f"fork runner exited unexpectedly:\n{err}")
        resp = json.loads(line)
        return subprocess.CompletedProcess(
            argv, resp["returncode"], resp["stdout"], resp["stderr"]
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


def _exec(
    runner: _ForkRunner | None, argv: list[str], values: dict[str, Any], cwd: Path
) -> subprocess.CompletedProcess[str]:
    if runner is None:
        return _run(argv, values, cwd)
    return runner.run(argv, values, cwd)


_ISSUER_KEY = generate_private_key("EdDSA")


#: An asymmetric-JWT issuer (identity mints): JWT_SECRET is optional for the
#: kernel there, but identity keys its emailed tokens with it.
_ASYMMETRIC_ISSUER: dict[str, Any] = {
    **_DEV_BASE,
    "JWT_ALGORITHM": "EdDSA",
    "JWT_PRIVATE_KEY": private_pem(_ISSUER_KEY),
    "JWT_KID": "k1",
    "JWT_PUBLIC_KEYS": {"k1": public_pem(_ISSUER_KEY)},
}


#: module refusal -> (environment, reason that must be reported). Each names
#: its module set, so the case holds whatever else is installed.
MODULE_CASES: dict[str, tuple[dict[str, Any], str]] = {
    "identity-twofa-key": (
        {
            **_MODULE_BASE,
            "SANDLOOM_MODULES": ["sandloom_identity"],
        },
        "module sandloom_identity: TWOFA_ENCRYPTION_KEY is required with ENVIRONMENT=prod",
    ),
    "identity-jwt-secret": (
        {
            **_ASYMMETRIC_ISSUER,
            "JWT_SECRET": "",
            "SANDLOOM_MODULES": ["sandloom_identity"],
        },
        "module sandloom_identity: identity requires JWT_SECRET",
    ),
    "billing-implicit-fake-psp": (
        {
            **_MODULE_BASE,
            "SANDLOOM_MODULES": ["sandloom_billing"],
        },
        "module sandloom_billing: BILLING_PROVIDER=fake is not allowed with ENVIRONMENT=prod",
    ),
    "billing-explicit-fake-psp": (
        {
            **_MODULE_BASE,
            "SANDLOOM_MODULES": ["sandloom_billing"],
            "BILLING_PROVIDER": "fake",
        },
        "module sandloom_billing: BILLING_PROVIDER=fake is not allowed with ENVIRONMENT=prod",
    ),
    "billing-stripe-without-keys": (
        {
            **_MODULE_BASE,
            "SANDLOOM_MODULES": ["sandloom_billing"],
            "BILLING_PROVIDER": "stripe",
        },
        "module sandloom_billing: BILLING_PROVIDER=stripe requires variables: "
        "STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET",
    ),
}


@pytest.mark.subprocess_probe
@pytest.mark.parametrize("entry", sorted(COMPOSED_ENTRY_POINTS))
@pytest.mark.parametrize("case", sorted(MODULE_CASES))
def test_module_refusal_stops_every_composed_entry_point(
    case: str, entry: str, tmp_path: Path, _runner: _ForkRunner | None
) -> None:
    """A module's production refusal stops every process that builds the
    composition, not only the API's lifespan: exit 1, the kernel prefix and
    the module's reason as the last line."""
    values, reason = MODULE_CASES[case]
    proc = _exec(_runner, COMPOSED_ENTRY_POINTS[entry], values, tmp_path)
    assert proc.returncode == 1, (proc.returncode, proc.stderr[-2000:])
    last = proc.stderr.strip().splitlines()[-1]
    assert last.startswith(INVALID_CONFIGURATION), proc.stderr[-2000:]
    assert reason in last, last


@pytest.mark.subprocess_probe
@pytest.mark.parametrize("case", sorted(MODULE_CASES))
def test_config_dump_is_not_forced_to_build_the_composition(
    case: str, tmp_path: Path, _runner: _ForkRunner | None
) -> None:
    """``sandloom config dump --kernel-only`` reads the kernel's settings only:
    a module refusal does not reach it (it builds no composition). The default
    dump builds the composition in collect mode and diagnoses the refusal
    (exit 0, ADR-0015 decision 8)."""
    values, reason = MODULE_CASES[case]
    proc = _exec(_runner, _cli("config", "dump", "--kernel-only"), values, tmp_path)
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert INVALID_CONFIGURATION not in proc.stderr
    diagnosed = _exec(_runner, _cli("config", "dump"), values, tmp_path)
    assert diagnosed.returncode == 0, diagnosed.stderr[-2000:]
    assert INVALID_CONFIGURATION not in diagnosed.stderr
    assert f"# INVALID - {reason}" in diagnosed.stdout


@pytest.mark.subprocess_probe
def test_module_cases_build_once_the_configuration_is_fixed(
    tmp_path: Path, _runner: _ForkRunner | None
) -> None:
    """Control: the module-case environment builds the app once both module
    settings are fixed, so each case above fails on its own reason only."""
    values = {
        **_MODULE_BASE,
        "SANDLOOM_MODULES": ["sandloom_identity", "sandloom_billing"],
        "TWOFA_ENCRYPTION_KEY": "9f1c4e7a2b8d6035e1f94c7ab23d58e06f7b1a9c4d2e85f3071b6c9ae4d2f815",
        "SANDLOOM_ACCEPTED_RISKS": ["billing.fake_psp_in_prod", "log_notifier_in_prod"],
    }
    proc = _exec(
        _runner,
        [sys.executable, "-c", "import sandloom_standard.main; print('built')"],
        values,
        tmp_path,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert proc.stdout.strip().endswith("built")


@pytest.mark.subprocess_probe
@pytest.mark.parametrize("entry", sorted(COMPOSED_ENTRY_POINTS))
def test_billing_variables_do_not_reach_a_process_without_billing(
    entry: str, tmp_path: Path, _runner: _ForkRunner | None
) -> None:
    """B-C4 (ADR-0015): an explicit ``BILLING_PROVIDER=fake`` (or ``stripe``
    with no keys) in prod is billing's to refuse, so a process that does not
    load billing neither validates nor refuses it, in every entry point.

    Identity issues tokens, so the lean root refuses it with SANDLOOM-B035 (no
    claim-authorities map); the composition is built under the standard root,
    which assigns the batteries' authorities."""
    argv = (
        [sys.executable, "-c", "import sandloom_standard.main"]
        if entry == "app"
        else COMPOSED_ENTRY_POINTS[entry]
    )
    for billing in ({"BILLING_PROVIDER": "fake"}, {"BILLING_PROVIDER": "stripe"}):
        values = {
            **_MODULE_BASE,
            "SANDLOOM_MODULES": ["sandloom_identity"],
            "TWOFA_ENCRYPTION_KEY": "9f1c4e7a2b8d6035e1f94c7ab23d58e06f7b1a9c4d2e85f3071b6c9ae4d2f815",
            "SANDLOOM_ACCEPTED_RISKS": ["log_notifier_in_prod"],
            "SANDLOOM_COMPOSITION_ROOT": "sandloom_standard.main",
            **billing,
        }
        proc = _exec(_runner, argv, values, tmp_path)
        assert INVALID_CONFIGURATION not in proc.stderr, (billing, proc.stderr[-2000:])


@pytest.mark.subprocess_probe
def test_asymmetric_issuer_with_jwt_secret_builds(
    tmp_path: Path, _runner: _ForkRunner | None
) -> None:
    """Control for ``identity-jwt-secret``: the same asymmetric issuer builds
    once ``JWT_SECRET`` is set, so that case fails on its own reason only."""
    values = {**_ASYMMETRIC_ISSUER, "SANDLOOM_MODULES": ["sandloom_identity"]}
    proc = _exec(
        _runner,
        [sys.executable, "-c", "import sandloom_standard.main; print('built')"],
        values,
        tmp_path,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert proc.stdout.strip().endswith("built")
