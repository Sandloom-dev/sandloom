"""Docker build-context check for application image secrets (G-DEPLOY-SECRETS).

Split from ``src/sandloom/core/tests/test_image_secrets.py``: invokes the
``docker`` binary, so it lives with integration tests and runs only outside
the pure fast suite.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from sandloom.core.cli.image_secrets import secret_files
from sandloom.core.cli.project import generate_project

pytestmark = [pytest.mark.integration, pytest.mark.slow]

#: Secret files the generators write (and one nested ``.env`` by hand).
SECRETS = (
    ".env",
    ".env.test",
    "deploy/.env.microservices",
    "deploy/keys/jwt_private_key",
    "deploy/keys/rpc_private_key",
    "deploy/keys/rpc_dh_private_key",
    "deploy/tls/server.pem",
    "probe/modules/example/.env",
)


def _with_secrets(root: Path) -> None:
    for rel in SECRETS:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("SECRET=1\n")


@pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker")
def test_docker_agrees_the_context_has_no_secret(tmp_path: Path) -> None:
    """The real build context, as Docker filters it with the generated
    ``.dockerignore`` (exported, nothing pulled or run)."""
    generate_project("probe", tmp_path / "app")
    root = tmp_path / "app" / "probe"
    _with_secrets(root)
    probe = tmp_path / "Dockerfile.context"
    probe.write_text("FROM scratch\nCOPY . /\n")
    out = tmp_path / "context"
    done = subprocess.run(
        [
            "docker",
            "build",
            "-q",
            "-f",
            str(probe),
            "--output",
            f"type=local,dest={out}",
            str(root),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        pytest.skip(f"docker build unavailable: {done.stderr[-300:]}")
    assert secret_files(out) == []
    assert (out / ".env.example").is_file() and (out / "probe" / "asgi.py").is_file()
