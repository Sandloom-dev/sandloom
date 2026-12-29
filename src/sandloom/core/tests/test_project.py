"""`sandloom new` project generator tests.

A generated app must be a *standalone* project that consumes the framework as a
dependency: its own namespace, valid Python, a derived module list (every
module of ``<app>.modules``), Public API 1.0 code (``sandloom.sdk``), and modules
that never absolute-import the app's own package.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from sandloom.core.cli.project import generate_project
from sandloom.core.tests._root_support import redis_free_infra_env


def _nested_infra(*, eventbus: bool = False) -> str:
    """The ``INFRA`` (JSON) of a generated app run on this run's test Redis:
    the app's own Redis instances, the cache's on the test cache url, the
    persistent ones on the test broker url, and the kernel's ``memory`` drivers
    where the venv has no ``sandloom-redis`` (``redis_free_infra_env``)."""
    import os

    from sandloom.core.cli.stack_files import infra_json

    cache = os.environ.get("SANDLOOM_TEST_CACHE_URL") or "redis://localhost:6380/0"
    broker = os.environ.get("SANDLOOM_TEST_BROKER_URL") or "redis://localhost:6380/1"
    infra = json.loads(infra_json(cache, broker, eventbus=eventbus))
    infra.update(json.loads(redis_free_infra_env().get("INFRA", "{}")))
    return json.dumps(infra)


def _forget_probe_app() -> None:
    for name in [m for m in sys.modules if m == "probe" or m.startswith("probe.")]:
        del sys.modules[name]


@pytest.fixture(autouse=True)
def _a_fresh_probe_app() -> Iterator[None]:
    """Each test generates its own ``probe`` app in its own directory. A
    ``probe`` package another test left in ``sys.modules`` (or this file's own
    gate imports) would be imported instead of the generated one
    (SANDLOOM-T019: ``probe.modules.gadgets`` cannot be imported), so none is
    kept before or after a test."""
    path = list(sys.path)
    _forget_probe_app()
    try:
        yield
    finally:
        sys.path[:] = path
        _forget_probe_app()


def _read(root: Path, rel: str) -> str:
    return (root / rel).read_text()


def _ruff_cmd() -> list[str]:
    ruff = shutil.which("ruff")
    return [ruff] if ruff else [sys.executable, "-m", "ruff"]


_TEMPLATE_CACHE: dict[tuple[str, str, tuple[str, ...]], Path] = {}
_TEMPLATE_ROOT: Path | None = None


@pytest.fixture(scope="module", autouse=True)
def _init_template_cache(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Generate common read-only ``probe`` app templates once per module and
    serve isolated copies via :func:`_copy_project`."""
    global _TEMPLATE_ROOT
    _TEMPLATE_ROOT = tmp_path_factory.mktemp("project-templates")
    _TEMPLATE_CACHE.clear()
    try:
        yield
    finally:
        _TEMPLATE_CACHE.clear()
        _TEMPLATE_ROOT = None


def _copy_project(
    name: str,
    tmp_path: Path,
    *,
    sample_module: str = "example",
    with_batteries: list[str] | None = None,
) -> Path:
    assert _TEMPLATE_ROOT is not None
    key = (name, sample_module, tuple(with_batteries or ()))
    src = _TEMPLATE_CACHE.get(key)
    if src is None:
        bucket = _TEMPLATE_ROOT / f"tpl-{len(_TEMPLATE_CACHE)}"
        bucket.mkdir()
        generate_project(
            name,
            bucket,
            sample_module=sample_module,
            with_batteries=with_batteries,
        )
        src = bucket / name
        _TEMPLATE_CACHE[key] = src
    dst = tmp_path / name
    shutil.copytree(src, dst)
    return dst


def test_generate_minimal_project(tmp_path: Path) -> None:
    created = generate_project("probe", tmp_path, sample_module="gadgets")
    root = tmp_path / "probe"
    assert created

    # Core project files exist.
    for rel in (
        "pyproject.toml",
        "README.md",
        ".env.example",
        ".env.test",
        "probe/asgi.py",
        "probe/modules/__init__.py",
        "tests/test_smoke.py",
        "probe/modules/gadgets/migrations/versions/0001_gadgets_baseline.py",
        "architecture_rules.yml",
        "deploy/docker-compose.yml",
        "probe/modules/gadgets/__init__.py",
    ):
        assert (root / rel).exists(), f"missing {rel}"

    # Every generated .py file parses.
    for path in created:
        if path.suffix == ".py":
            ast.parse(path.read_text())


def test_minimal_app_loads_only_its_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No module list to edit: the composition root derives it (G-MODULE-19)."""
    from sandloom.sdk.app import app_modules

    _copy_project("probe", tmp_path, sample_module="gadgets")
    root = tmp_path / "probe"
    assert "SANDLOOM_MODULES=" not in _read(root, ".env.test")
    assert "BUNDLED: list[str] = []" in _read(root, "probe/asgi.py")
    monkeypatch.syspath_prepend(str(root))
    # Another test in this process may have imported a different "probe" app.
    for name in [m for m in sys.modules if m == "probe" or m.startswith("probe.")]:
        monkeypatch.delitem(sys.modules, name)
    assert app_modules("probe.modules") == ["probe.modules.gadgets"]


def test_with_batteries_orders_modules(tmp_path: Path) -> None:
    generate_project(
        "shop",
        tmp_path,
        with_batteries=["billing", "identity"],  # given out of order
        sample_module="catalog",
    )
    root = tmp_path / "shop"
    # canonical order is identity, tenancy (skipped), billing; then app
    # modules. Installed modules are named by their entry-point names.
    asgi = _read(root, "shop/asgi.py")
    assert 'BUNDLED: list[str] = ["identity", "billing"]' in asgi
    assert 'app_modules("shop.modules")' in asgi


@pytest.mark.parametrize("app", ["shop", "a_rather_long_application_name_x"])
def test_the_app_writes_its_claim_authorities(tmp_path: Path, app: str) -> None:
    """ADR-0014: the generated root assigns the chosen batteries' claims, and
    ``ruff format`` leaves the root as written (the app's own format gate)."""
    generate_project(app, tmp_path, with_batteries=["billing", "identity"])
    asgi = _read(tmp_path / app, f"{app}/asgi.py")
    (assigned,) = [
        node.value
        for node in ast.parse(asgi).body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "CLAIM_AUTHORITIES"
        and node.value is not None
    ]
    assert isinstance(assigned, ast.Dict)
    assert {
        ast.literal_eval(key): value.id
        if isinstance(value, ast.Name)
        else ast.literal_eval(value)
        for key, value in zip(assigned.keys, assigned.values, strict=True)
    } == {
        "issuer": "sandloom_identity",
        "roles": "sandloom_identity",
        "permissions": "sandloom_identity",
        "email": "sandloom_identity",
        "email_verified": "sandloom_identity",
        "subscription_status": "_BILLING_AUTHORITY",
        "plan_code": "_BILLING_AUTHORITY",
        "features": "_BILLING_AUTHORITY",
        "limits": "_BILLING_AUTHORITY",
    }
    assert (
        '_BILLING_AUTHORITY = Authority("billing", module="sandloom_billing", fail_safe=True)'
        in asgi
    )
    assert "claim_authorities=CLAIM_AUTHORITIES" in asgi
    formatted = subprocess.run(
        [*_ruff_cmd(), "format", "--diff", "-"],
        input=asgi,
        capture_output=True,
        text=True,
        check=False,
    )
    assert formatted.returncode == 0, formatted.stdout + formatted.stderr


def test_an_app_without_batteries_assigns_no_claim(tmp_path: Path) -> None:
    """No issuer, no authority: the map is empty, and still passed."""
    _copy_project("probe", tmp_path)
    asgi = _read(tmp_path / "probe", "probe/asgi.py")
    assert "CLAIM_AUTHORITIES: dict[str, str | Authority] = {}" in asgi
    assert "claim_authorities=CLAIM_AUTHORITIES" in asgi


def test_the_console_brings_identity_and_stays_off_in_production(
    tmp_path: Path,
) -> None:
    generate_project("shop", tmp_path, with_batteries=["admin"])
    root = tmp_path / "shop"
    assert 'BUNDLED: list[str] = ["identity", "admin"]' in _read(root, "shop/asgi.py")
    project = _read(root, "pyproject.toml")
    assert "sandloom-admin>=" in project
    assert "sandloom-identity>=" in project
    compose = _read(root, "deploy/docker-compose.yml")
    assert "ADMIN_CONSOLE_ENABLED: ${ADMIN_CONSOLE_ENABLED:-false}" in compose
    assert "TWOFA_ENCRYPTION_KEY" in compose
    # The switch is the console's declared setting: no console, no switch.
    _copy_project("probe", tmp_path)
    assert "ADMIN_CONSOLE" not in _read(tmp_path / "probe", "deploy/docker-compose.yml")


def test_apps_depend_on_sandloom_and_each_chosen_module_package(
    tmp_path: Path,
) -> None:
    import tomllib

    # Each --with module is its own ecosystem package, a compatible range.
    _copy_project("shop", tmp_path, with_batteries=["identity"])
    shop = tomllib.loads(_read(tmp_path / "shop", "pyproject.toml"))
    assert shop["project"]["dependencies"] == [
        "sandloom[postgres,redis,celery]>=0.7.0a22,<0.8",
        "sandloom-redis>=0.7.0a22,<0.8",
        "sandloom-celery>=0.7.0a22,<0.8",
        "sandloom-identity>=0.7.0a22,<0.8",
    ]

    # A minimal app depends on the kernel alone (+ its Redis/Celery drivers:
    # the generated compose runs redis and the Celery worker).
    _copy_project("probe", tmp_path)
    probe = tomllib.loads(_read(tmp_path / "probe", "pyproject.toml"))
    assert probe["project"]["dependencies"] == [
        "sandloom[postgres,redis,celery]>=0.7.0a22,<0.8",
        "sandloom-redis>=0.7.0a22,<0.8",
        "sandloom-celery>=0.7.0a22,<0.8",
    ]

    # A published app (no local checkout, so no `[tool.uv.sources]`) gets
    # sandloom-redis and sandloom-celery through the `redis` and `celery`
    # extras alone.
    generate_project("published", tmp_path, framework_source="pypi")
    published = tomllib.loads(_read(tmp_path / "published", "pyproject.toml"))
    assert published["project"]["dependencies"] == [
        "sandloom[postgres,redis,celery]>=0.7.0a22,<0.8",
    ]
    assert "tool" not in published or "sources" not in published["tool"].get("uv", {})


def test_generated_app_installs_the_fast_extra(tmp_path: Path) -> None:
    # The native accelerators the framework's own image runs: an optional
    # `fast` extra (sandloom[fast]) that dev installs and the generated
    # Dockerfile exports, so tests and production run the same engines.
    import tomllib

    _copy_project("probe", tmp_path)
    root = tmp_path / "probe"
    data = tomllib.loads(_read(root, "pyproject.toml"))
    extras = data["project"]["optional-dependencies"]
    assert extras["fast"] == ["sandloom[fast]"]
    assert "probe[fast]" in extras["dev"]
    dockerfile = _read(root, "Dockerfile")
    assert "uv export --frozen --no-dev --extra fast" in dockerfile
    assert "uv pip compile pyproject.toml --extra fast" in dockerfile

    # An explicit override wins over both.
    generate_project(
        "custom",
        tmp_path,
        with_batteries=["identity"],
        framework_req="sandloom==0.7.0a22",
    )
    custom_pyproject = _read(tmp_path / "custom", "pyproject.toml")
    assert '"sandloom==0.7.0a22"' in custom_pyproject


def test_asgi_reuses_framework_factory(tmp_path: Path) -> None:
    _copy_project("probe", tmp_path)
    asgi = _read(tmp_path / "probe", "probe/asgi.py")
    imports = {
        alias.name
        for node in ast.parse(asgi).body
        if isinstance(node, ast.ImportFrom) and node.module == "sandloom.sdk.app"
        for alias in node.names
    }
    assert {"app_modules", "create_app"} <= imports
    assert "sandloom.main" not in asgi
    assert "app = create_app(\n" in asgi and "default_modules=" in asgi
    assert 'title="probe"' in asgi  # the start page and the API docs name the app


def test_generated_module_is_namespace_portable(tmp_path: Path) -> None:
    _copy_project("probe", tmp_path, sample_module="gadgets")
    mod_root = tmp_path / "probe" / "probe" / "modules" / "gadgets"
    for path in mod_root.rglob("*.py"):
        # The module's Alembic chain (migrations/) is a standalone runner: it
        # names its own models by absolute path (the prefix is baked in at
        # generation time) and uses the core migration helper — both legitimate.
        if "migrations" in path.parts:
            continue
        for line in path.read_text().splitlines():
            s = line.strip()
            if s.startswith(("import sandloom", "from sandloom")):
                assert s.startswith(("from sandloom.sdk", "import sandloom.sdk")), (
                    f"non-1.0 framework import in {path}: {s}"
                )
            assert "probe.modules.gadgets" not in s or path.name == "__init__.py"


def test_rejects_bad_app_name(tmp_path: Path) -> None:
    for bad in ("Probe", "1app", "has-dash", "", "class", "async", "app\n"):
        with pytest.raises(ValueError):
            generate_project(bad, tmp_path)


@pytest.mark.parametrize("name", ["class", "async", "orders\n"])
def test_rejects_invalid_sample_module_name(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValueError):
        generate_project("probe", tmp_path, sample_module=name)
    assert not (tmp_path / "probe").exists()


def test_rejects_unknown_battery(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        generate_project("probe", tmp_path, with_batteries=["analytics"])


def test_refuses_overwrite(tmp_path: Path) -> None:
    generate_project("probe", tmp_path)
    with pytest.raises(FileExistsError):
        generate_project("probe", tmp_path)


# --------------------------------------------------------------------------- #
# Generated deploy artefacts must actually start (regression: ENVIRONMENT was
# "production" -> Settings ValidationError; build context had no Dockerfile; no
# migrate step; JWT placeholder accepted in prod).
# --------------------------------------------------------------------------- #
def _compose(root: Path) -> dict[str, Any]:
    import yaml

    loaded = yaml.safe_load(_read(root, "deploy/docker-compose.yml"))
    assert isinstance(loaded, dict)
    return loaded


def _interpolate(value: object, env: dict[str, str]) -> str:
    """Minimal docker-compose ``${VAR}`` / ``${VAR:-d}`` / ``${VAR:?msg}``."""

    def repl(m: re.Match[str]) -> str:
        name, op, arg = m.group(1), m.group(2), m.group(3)
        if env.get(name):
            return env[name]
        if op == ":-":
            return arg or ""
        raise AssertionError(f"compose requires {name}: {arg}")

    return re.sub(r"\$\{(\w+)(?:(:[-?])([^}]*))?\}", repl, str(value))


def test_generated_deploy_files_exist_and_build_from_project_root(
    tmp_path: Path,
) -> None:
    _copy_project("probe", tmp_path)
    root = tmp_path / "probe"
    for rel in ("Dockerfile", ".dockerignore", ".env", "deploy/docker-compose.yml"):
        assert (root / rel).exists(), rel
    compose = _compose(root)
    for svc in ("app", "migrate"):
        build = compose["services"][svc]["build"]
        built_from = (
            root / "deploy" / build["context"] / build["dockerfile"]
        ).resolve()
        assert built_from == (root / "Dockerfile").resolve()
    migrate = compose["services"]["migrate"]
    assert migrate["command"] == ["sandloom", "migrate", "upgrade-all", "--apply"]
    assert compose["services"]["app"]["depends_on"]["migrate"] == {
        "condition": "service_completed_successfully"
    }
    dockerfile = _read(root, "Dockerfile")
    assert "USER appuser" in dockerfile
    assert "probe.asgi:app" in dockerfile
    assert ".env\n" in _read(root, ".dockerignore")


@pytest.mark.parametrize("mode", ["single", "multi"])
def test_generated_compose_env_validates_against_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    import secrets
    import uuid

    from sandloom.core.config.settings import Settings

    _copy_project("probe", tmp_path)
    compose = _compose(tmp_path / "probe")
    shell = {
        "JWT_SECRET": secrets.token_hex(32),
        "INTERNAL_API_TOKEN": secrets.token_hex(32),
        "TWOFA_ENCRYPTION_KEY": secrets.token_hex(32),
        "TENANCY_MODE": mode,
    }
    tenant = uuid.uuid4() if mode == "single" else None
    if tenant is not None:
        shell["SINGLE_TENANT_ID"] = str(tenant)
    for svc in ("app", "migrate", "worker", "beat"):
        # A null map value tells Compose to take the key from the operator's
        # environment or leave it unset, never to pass the string "None".
        env = {
            k: shell.get(k) if v is None else _interpolate(v, shell)
            for k, v in compose["services"][svc]["environment"].items()
        }
        assert env["ENVIRONMENT"] == "prod"
        with monkeypatch.context() as process:
            for key, value in env.items():
                if value is None:
                    process.delenv(key, raising=False)
                else:
                    process.setenv(key, value)
            cfg = Settings(_env_file=None)  # type: ignore[call-arg]
        assert cfg.is_prod
        assert cfg.tenancy_mode == mode
        assert cfg.single_tenant_id == tenant
        assert cfg.sandloom_modules == []  # derived by the composition root
        assert cfg.contract_dto_packages == ["probe.shared"]


def test_env_files_secret_handling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pydantic import ValidationError

    from sandloom.core.config.settings import Settings

    _copy_project("probe", tmp_path)
    root = tmp_path / "probe"
    example = _read(root, ".env.example")
    local = _read(root, ".env")
    placeholder = "change_me_in_production_use_openssl_rand_hex_32"
    assert f"JWT_SECRET={placeholder}" in example
    secret_line = next(ln for ln in local.splitlines() if ln.startswith("JWT_SECRET="))
    assert placeholder not in secret_line
    assert len(secret_line.split("=", 1)[1]) == 64
    # The placeholder must never pass production validation.
    for key, value in {
        "ENVIRONMENT": "prod",
        "DATABASE_URL": "postgresql+asyncpg://u:p@h:5432/d",
        "JWT_SECRET": placeholder,
    }.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(ValidationError, match="placeholder"):
        Settings(_env_file=None)  # type: ignore[call-arg]


def _generated_infra(root: Path, name: str, key: str = "INFRA") -> dict[str, Any]:
    """The ``INFRA`` of an env file or compose ``environment`` of ``root``."""
    text = _read(root, name)
    line = next(ln for ln in text.splitlines() if ln.strip().startswith(f"{key}"))
    raw = line.split("=" if name.startswith(".env") else ":", 1)[1].strip()
    parsed: dict[str, Any] = json.loads(raw.strip("'"))
    return parsed


def test_generated_env_and_compose_give_each_redis_instance_its_own_url(
    tmp_path: Path,
) -> None:
    """One explicit url per Redis instance of ``DEFAULT_INFRA`` (no CACHE_URL /
    BROKER_URL), and no persistent instance on the cache's host, port and
    database (the startup warning)."""
    _copy_project("probe", tmp_path)
    root = tmp_path / "probe"
    spec = importlib.util.spec_from_file_location(
        "probe_selection", root / "probe" / "__init__.py"
    )
    assert spec is not None and spec.loader is not None
    selection = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(selection)
    selected = {
        (capability, name)
        for capability, instances in selection.DEFAULT_INFRA.items()
        for name in instances
    } - {("database", "default")}
    for file, key, bus in (
        (".env.test", "INFRA", False),  # the in-process bus is named there
        ("deploy/docker-compose.yml", "  INFRA", True),
    ):
        infra = _generated_infra(root, file, key.strip())
        named = {(c, n) for c, instances in infra.items() for n in instances}
        assert named == selected - (set() if bus else {("eventbus", "default")}), file
        cache_url = infra["cache"]["default"]["url"]
        for capability in ("atomic_store", "lease", "eventbus", "taskqueue"):
            for spec in infra.get(capability, {}).values():
                assert cache_url not in spec.values(), (file, capability)
    for name in (".env", ".env.example", ".env.test", "deploy/docker-compose.yml"):
        text = _read(root, name)
        assert "CACHE_URL" not in text and "BROKER_URL" not in text, name


# --------------------------------------------------------------------------- #
# D4: the generated manifest is the one `sandloom check` reads (keys + public API)
# --------------------------------------------------------------------------- #
def test_generated_manifest_is_enforced_by_sandloom_check(tmp_path: Path) -> None:
    from sandloom.core.archcheck import load_rules, run_checks

    _copy_project("probe", tmp_path, sample_module="gadgets")
    root = tmp_path / "probe"
    rules = load_rules(root / "architecture_rules.yml")
    assert rules.modules_package == "probe.modules"
    assert rules.business_modules() == ["gadgets"]
    # The enforced public API is sandloom.sdk: the kernel is not on it.
    assert {"sandloom.sdk", "sandloom.sdk.projections"} <= rules.public_api
    assert not [e for e in rules.public_api if e.startswith("sandloom.core")]
    assert run_checks(rules) == [], "a fresh project must pass sandloom check"

    from sandloom.core.cli import add

    add.add_module("widgets", add.layout(root))
    svc = root / "probe" / "modules" / "widgets" / "leak.py"
    svc.write_text(
        "from probe.modules.gadgets.models import GadgetsExample\n"
        "from sandloom_identity.services.token_service import TokenService\n"
        "from sandloom.core._internal.db_provider import get_db\n"
        "async def f(db):\n    await db.commit()\n"
    )
    found = {v.rule for v in run_checks(rules) if v.file == svc}
    assert {
        "module-boundaries",
        "framework-imports",
        "infra-imports",
        "uow-boundary",
    } <= found


def test_sandloom_check_cli_exit_codes(tmp_path: Path) -> None:
    from sandloom.core.cli.check import main as check_main

    _copy_project("probe", tmp_path, sample_module="gadgets")
    rules = tmp_path / "probe" / "architecture_rules.yml"
    assert check_main(["--rules", str(rules)]) == 0
    assert check_main(["--rules", str(tmp_path / "missing.yml")]) == 2
    assert check_main(["--rules", str(rules), "--only", "nope"]) == 2
    leak = tmp_path / "probe" / "probe" / "modules" / "gadgets" / "x.py"
    leak.write_text("async def f(db):\n    await db.rollback()\n")
    assert check_main(["--rules", str(rules)]) == 1


def test_the_former_manifest_key_is_refused(tmp_path: Path) -> None:
    """`allowed_framework_imports` is refused, never silently ignored."""
    from sandloom.core.archcheck import load_rules
    from sandloom.core.archcheck.manifest import ManifestError

    (tmp_path / "app" / "modules" / "m").mkdir(parents=True)
    (tmp_path / "app" / "modules" / "m" / "__init__.py").write_text("")
    manifest = tmp_path / "architecture_rules.yml"
    manifest.write_text(
        "modules_path: app/modules\nallowed_framework_imports: [sandloom.core.di, sandloom.shared]\n"
    )
    with pytest.raises(ManifestError, match="public_api"):
        load_rules(manifest)


def test_generated_ci_and_precommit_run_sandloom_check(tmp_path: Path) -> None:
    import yaml

    _copy_project("probe", tmp_path)
    root = tmp_path / "probe"
    ci = yaml.safe_load(_read(root, ".github/workflows/ci.yml"))
    steps = [s.get("run", "") for s in ci["jobs"]["checks"]["steps"]]
    assert any("sandloom test --ci" in run for run in steps)  # sandloom check included
    hooks = yaml.safe_load(_read(root, ".pre-commit-config.yaml"))
    ids = [h["id"] for repo in hooks["repos"] for h in repo["hooks"]]
    assert "sandloom-check" in ids


@pytest.mark.parametrize(
    "with_batteries",
    [
        pytest.param([], id="lean"),
        pytest.param(["identity", "tenancy", "billing", "admin"], id="standard"),
    ],
)
def test_generated_ci_runs_tests_on_postgresql_by_default(
    tmp_path: Path, with_batteries: list[str]
) -> None:
    """Generated app CI starts PostgreSQL and runs ``sandloom test --ci --full``
    against it by default via the committed ``.env.test`` (never SQLite)."""
    from urllib.parse import urlparse

    import yaml

    _copy_project("probe", tmp_path, with_batteries=with_batteries)
    root = tmp_path / "probe"

    ci_text = _read(root, ".github/workflows/ci.yml")
    assert "sqlite" not in ci_text.lower()
    ci = yaml.safe_load(ci_text)
    job = ci["jobs"]["checks"]

    pg = job["services"]["postgres"]
    assert pg["image"].startswith("postgres:")
    pg_env = pg["env"]
    assert pg_env["POSTGRES_DB"]
    assert pg_env["POSTGRES_USER"]
    assert pg_env["POSTGRES_PASSWORD"]
    host_port, container_port = str(pg["ports"][0]).split(":", 1)
    assert container_port == "5432"
    assert "pg_isready" in pg["options"]

    test_steps = [s for s in job["steps"] if "sandloom test --ci" in s.get("run", "")]
    assert test_steps
    assert "--full" in test_steps[0]["run"]
    for env_block in (ci.get("env"), job.get("env"), test_steps[0].get("env")):
        if env_block:
            for val in env_block.values():
                assert "sqlite" not in str(val).lower()

    env_test = _live_lines(_read(root, ".env.test"))
    url = urlparse(env_test["DATABASE_URL"])
    assert url.scheme == "postgresql+asyncpg"
    assert url.username == pg_env["POSTGRES_USER"]
    assert url.password == pg_env["POSTGRES_PASSWORD"]
    assert url.port == int(host_port)
    assert url.path.lstrip("/") == pg_env["POSTGRES_DB"]

    ignored = {line.strip() for line in _read(root, ".gitignore").splitlines()}
    assert ".env.test" not in ignored
    assert ".env.test.local" in ignored


def test_dev_tool_pins_match_framework() -> None:
    """Generated apps pin the framework's own ruff/mypy/pytest versions."""
    from sandloom.core.cli.project import DEV_TOOL_PINS

    pyproject = Path(__file__).resolve().parents[4] / "pyproject.toml"
    if not pyproject.exists():  # installed wheel: no source tree to compare
        pytest.skip("framework pyproject.toml not available")
    pins = {
        m.group(1).lower()
        for m in re.finditer(
            r'^\s*"([A-Za-z0-9_.-]+==[^"]+)"', pyproject.read_text(), re.M
        )
    }
    for pin in DEV_TOOL_PINS:
        assert pin.lower() in pins, f"{pin} drifted from the framework pins"


# --------------------------------------------------------------------------- #
# D3/D6: worker + beat services; no project-level Alembic chain
# --------------------------------------------------------------------------- #
def test_compose_has_framework_worker_and_beat(tmp_path: Path) -> None:
    _copy_project("probe", tmp_path)
    services = _compose(tmp_path / "probe")["services"]
    for svc in ("worker", "beat"):
        cmd = services[svc]["command"]
        assert cmd[:2] == ["sandloom", svc]
        assert services[svc]["environment"]["SANDLOOM_COMPOSITION_ROOT"] == "probe.asgi"
        assert services[svc]["depends_on"]["migrate"] == {
            "condition": "service_completed_successfully"
        }


def test_identity_apps_require_twofa_key(tmp_path: Path) -> None:
    _copy_project("shop", tmp_path, with_batteries=["identity"])
    env = _compose(tmp_path / "shop")["services"]["worker"]["environment"]
    with pytest.raises(AssertionError, match="TWOFA_ENCRYPTION_KEY"):
        _interpolate(env["TWOFA_ENCRYPTION_KEY"], {})
    _copy_project("probe", tmp_path)
    plain = _compose(tmp_path / "probe")["services"]["app"]["environment"]
    assert "TWOFA_ENCRYPTION_KEY" not in plain


def test_mail_apps_expose_a_real_notifier_and_name_the_demo_risk(
    tmp_path: Path,
) -> None:
    """identity / tenancy require an email notifier: the app's compose passes the
    backend choice through (the smtp options live in the INFRA instance, not in
    flat settings) and says what a mail-less demo accepts."""
    for battery in ("identity", "tenancy"):
        generate_project(f"shop_{battery}", tmp_path, with_batteries=[battery])
        root = tmp_path / f"shop_{battery}"
        env = _compose(root)["services"]["app"]["environment"]
        assert "NOTIFIER_BACKEND" in env, battery
        # the flat default is not written: the composition's driver stays
        assert env["NOTIFIER_BACKEND"] == "${NOTIFIER_BACKEND:-}", battery
        for removed in ("SMTP_HOST", "SMTP_FROM", "SMTP_USE_TLS"):
            assert removed not in env, (battery, removed)
        assert "log_notifier_in_prod" in _read(root, "deploy/docker-compose.yml")
    generate_project("probe_nomail", tmp_path, with_batteries=["billing"])
    plain = _compose(tmp_path / "probe_nomail")["services"]["app"]["environment"]
    assert "NOTIFIER_BACKEND" not in plain


def test_the_env_files_write_no_flat_storage_default(tmp_path: Path) -> None:
    """``STORAGE_TYPE=local`` is the default, so a fresh app does not write it
    (a flat setting replaces the composition's driver and warns); the path the
    local store needs stays."""
    root = _copy_project("probe", tmp_path)
    for name in (".env", ".env.test"):
        lines = _read(root, name).splitlines()
        assert not any(line.startswith("STORAGE_TYPE=") for line in lines), name
        assert any(line.startswith("STORAGE_PATH=") for line in lines), name


def _live_lines(text: str) -> dict[str, str]:
    """The ``KEY=value`` lines of an env file that are not comments."""
    return dict(
        line.split("=", 1)
        for line in text.splitlines()
        if "=" in line and not line.startswith("#")
    )


def test_a_no_batteries_app_binds_one_tenant_in_its_env(tmp_path: Path) -> None:
    """No module vouches for a tenant, so the default ``multi`` mode answers
    every token's tenant route 400 / 403: the local ``.env`` binds one tenant
    (a UUID of its own per app), and ``.env.example`` keeps the lines commented
    for the deployment to decide."""
    import uuid

    from sandloom.core.config.settings import Settings

    generate_project("probe_one", tmp_path)
    generate_project("probe_two", tmp_path)
    ids = []
    for app in ("probe_one", "probe_two"):
        root = tmp_path / app
        live = _live_lines(_read(root, ".env"))
        assert live["TENANCY_MODE"] == "single"
        ids.append(uuid.UUID(live["SINGLE_TENANT_ID"]))
        # the app reads these lines as written
        loaded = Settings(  # type: ignore[call-arg]
            _env_file=root / ".env",
            DATABASE_URL="postgresql+asyncpg://u:p@h:5432/d",
        )
        assert loaded.tenancy_mode == "single"
        assert loaded.single_tenant_id == ids[-1]
        example = _read(root, ".env.example")
        assert "TENANCY_MODE" not in _live_lines(example)
        assert "SINGLE_TENANT_ID" not in _live_lines(example)
        assert f"# TENANCY_MODE=single\n# SINGLE_TENANT_ID={ids[-1]}\n" in example
        assert "TENANCY_MODE" not in _read(root, ".env.test")
        assert "`uv run sandloom dev token`" in _read(root, "README.md")
    assert ids[0] != ids[1]


@pytest.mark.parametrize("batteries", [[], ["identity"]])
def test_prod_without_tenancy_requires_explicit_mode(
    tmp_path: Path, batteries: list[str]
) -> None:
    """Every process in the generated monolith gets the operator's choice."""
    generate_project("probe_prod", tmp_path, with_batteries=batteries)
    services = _compose(tmp_path / "probe_prod")["services"]
    for service in ("app", "migrate", "worker", "beat"):
        env = services[service]["environment"]
        with pytest.raises(AssertionError, match="compose requires TENANCY_MODE"):
            _interpolate(env["TENANCY_MODE"], {})
        for mode in ("single", "multi"):
            assert _interpolate(env["TENANCY_MODE"], {"TENANCY_MODE": mode}) == mode
        # A null map entry forwards a configured UUID, without assigning ""
        # (not a UUID) when the operator chooses multi and leaves it unset.
        assert env["SINGLE_TENANT_ID"] is None


@pytest.mark.parametrize(
    "batteries",
    [["tenancy"], ["identity", "tenancy"], ["identity", "tenancy", "billing"]],
)
def test_an_app_with_tenancy_writes_no_tenancy_lines(
    tmp_path: Path, batteries: list[str]
) -> None:
    """The tenancy module grants tenants, so the default ``multi`` mode stays."""
    generate_project("probe_with", tmp_path, with_batteries=batteries)
    root = tmp_path / "probe_with"
    for name in (".env", ".env.example"):
        text = _read(root, name)
        assert "TENANCY_MODE" not in text, name
        assert "SINGLE_TENANT_ID" not in text, name
    prod = _compose(root)["services"]["app"]["environment"]
    assert "TENANCY_MODE" not in prod
    assert "SINGLE_TENANT_ID" not in prod
    readme = _read(root, "README.md")
    assert "no identity and no tenancy battery" not in readme
    assert "composes no tenancy battery" not in readme


@pytest.mark.parametrize(
    "batteries",
    [["identity"], ["billing"], ["admin"], ["identity", "billing"]],
)
def test_an_app_with_batteries_but_no_tenancy_binds_one_tenant(
    tmp_path: Path, batteries: list[str]
) -> None:
    """Without the tenancy module no token names a tenant, so the default
    ``multi`` mode answers 400 ``tenant_required`` to every token, a real login
    included: the local ``.env`` binds one tenant, ``.env.example`` keeps the
    lines commented, and the README says so."""
    import uuid

    from sandloom.core.config.settings import Settings

    generate_project("probe_notenancy", tmp_path, with_batteries=batteries)
    root = tmp_path / "probe_notenancy"
    live = _live_lines(_read(root, ".env"))
    assert live["TENANCY_MODE"] == "single"
    tenant = uuid.UUID(live["SINGLE_TENANT_ID"])
    loaded = Settings(  # type: ignore[call-arg]
        _env_file=root / ".env",
        DATABASE_URL="postgresql+asyncpg://u:p@h:5432/d",
    )
    assert loaded.tenancy_mode == "single"
    assert loaded.single_tenant_id == tenant
    example = _read(root, ".env.example")
    assert "TENANCY_MODE" not in _live_lines(example)
    assert "SINGLE_TENANT_ID" not in _live_lines(example)
    assert f"# TENANCY_MODE=single\n# SINGLE_TENANT_ID={tenant}\n" in example
    assert "TENANCY_MODE" not in _read(root, ".env.test")
    readme = _read(root, "README.md")
    assert "composes no tenancy battery" in readme
    assert ("admin console's tenant scope" in readme) == ("admin" in batteries)


def test_billing_apps_must_choose_a_psp(tmp_path: Path) -> None:
    generate_project("shop", tmp_path, with_batteries=["billing"])
    env = _compose(tmp_path / "shop")["services"]["app"]["environment"]
    assert ":?" in env["BILLING_PROVIDER"]
    with pytest.raises(AssertionError, match="BILLING_PROVIDER"):
        _interpolate(env["BILLING_PROVIDER"], {})
    _copy_project("probe", tmp_path)
    plain = _compose(tmp_path / "probe")["services"]["app"]["environment"]
    assert "BILLING_PROVIDER" not in plain


def test_no_project_level_alembic_chain(tmp_path: Path) -> None:
    _copy_project("probe", tmp_path, sample_module="gadgets")
    root = tmp_path / "probe"
    assert not (root / "alembic").exists()
    assert not (root / "alembic.ini").exists()
    chain = root / "probe" / "modules" / "gadgets" / "migrations"
    assert (chain / "env.py").exists()
    assert (chain / "versions" / "0001_gadgets_baseline.py").exists()


@pytest.mark.integration
@pytest.mark.slow
@pytest.mark.parametrize("tenant_rls", [False, True])
def test_upgrade_all_on_freshly_generated_project(
    tmp_path: Path, tenant_rls: bool, _project_worker: _ProjectWorker
) -> None:
    """`sandloom new` + `sandloom add module` + `sandloom migrate upgrade-all --apply` on a
    brand-new database: the core chain (packaged with the framework) and both
    module chains apply, and a second run is an idempotent no-op."""
    import os
    import uuid

    import psycopg2
    from sqlalchemy.engine import make_url

    from sandloom.core.cli import add
    from sandloom.core.testing.workers import worker_env_values

    # The TEST database (CI exports DATABASE_URL; locally .env.test) —
    # never the `settings` snapshot, which comes from the dev .env.
    env_test = worker_env_values(Path(__file__).resolve().parents[4] / ".env.test")
    test_env = {**env_test, **os.environ}
    test_url = str(test_env.get("DATABASE_URL") or "")
    if not test_url:
        pytest.skip("no test DATABASE_URL configured")
    base = make_url(test_url.replace("+asyncpg", ""))
    if base.get_backend_name() != "postgresql":
        pytest.skip("needs the Postgres test service")
    dbname = f"{base.database}_gen_{uuid.uuid4().hex[:8]}"
    admin = {
        "host": base.host,
        "port": base.port,
        "user": base.username,
        "password": base.password,
        "dbname": base.database,
    }
    try:
        conn = psycopg2.connect(**admin)
    except psycopg2.OperationalError:
        pytest.skip("Postgres test service not reachable")
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(f'CREATE DATABASE "{dbname}"')
    conn.close()

    try:
        root = _copy_project("probe", tmp_path, sample_module="gadgets")
        add.add_module("widgets", add.layout(root))
        async_url = base.set(
            database=dbname, drivername="postgresql+asyncpg"
        ).render_as_string(hide_password=False)
        env = {
            **os.environ,
            "PYTHONPATH": str(root),
            "SANDLOOM_COMPOSITION_ROOT": "probe.asgi",
            "SANDLOOM_MODULES": json.dumps(
                ["probe.modules.gadgets", "probe.modules.widgets"]
            ),
            "ENVIRONMENT": "test",
            "DATABASE_URL": async_url,
            "JWT_SECRET": "x" * 40,
            "EVENT_BUS_BACKEND": "memory",
        }
        env["INFRA"] = json.dumps(
            {
                **json.loads(_nested_infra()),
                "database": {
                    "default": {
                        "url": async_url,
                        "tenant_rls": tenant_rls,
                    }
                },
            }
        )
        for _ in range(2):  # the second run must be a no-op
            code, out = _project_worker.run_migrate(
                root, env, ["upgrade-all", "--apply"], timeout=180
            )
            assert code == 0, out

        conn = psycopg2.connect(**{**admin, "dbname": dbname})
        with conn.cursor() as cur:
            cur.execute(
                "select table_name from information_schema.tables "
                "where table_schema = 'public'"
            )
            tables = {r[0] for r in cur.fetchall()}
            cur.execute(
                "SELECT relname, relrowsecurity, relforcerowsecurity "
                "FROM pg_class WHERE relname IN ('gadgets_items', 'widgets_items')"
            )
            assert set(cur.fetchall()) == {
                ("gadgets_items", tenant_rls, tenant_rls),
                ("widgets_items", tenant_rls, tenant_rls),
            }
            cur.execute(
                "SELECT tablename FROM pg_policies WHERE schemaname = 'public' "
                "AND tablename IN ('gadgets_items', 'widgets_items')"
            )
            assert {r[0] for r in cur.fetchall()} == (
                {"gadgets_items", "widgets_items"} if tenant_rls else set()
            )
            # Exercise the policies as an ordinary role, not the test superuser.
            # The role and probe rows roll back when this connection closes.
            role = f"generated_app_{uuid.uuid4().hex}"
            tenant = str(uuid.uuid4())
            cur.execute(f'CREATE ROLE "{role}" NOLOGIN NOSUPERUSER NOBYPASSRLS')
            cur.execute(f'GRANT USAGE ON SCHEMA public TO "{role}"')
            cur.execute(f'GRANT SELECT, INSERT ON gadgets_items TO "{role}"')
            cur.execute(f'SET LOCAL ROLE "{role}"')
            if tenant_rls:
                cur.execute(
                    "SELECT set_config('sandloom.tenant_id', %s, true)", (tenant,)
                )
            cur.execute(
                "INSERT INTO gadgets_items(id, tenant_id, owner_id, title) "
                "VALUES (%s, %s, %s, 'probe')",
                (str(uuid.uuid4()), tenant, str(uuid.uuid4())),
            )
            cur.execute("SELECT count(*) FROM gadgets_items")
            assert cur.fetchone()[0] == 1
            if tenant_rls:
                cur.execute(
                    "SELECT set_config('sandloom.tenant_id', %s, true)",
                    (str(uuid.uuid4()),),
                )
                cur.execute("SELECT count(*) FROM gadgets_items")
                assert cur.fetchone()[0] == 0
        conn.close()
        assert {"outbox_messages", "audit_log", "consumer_inbox"} <= tables
        assert {"gadgets_items", "widgets_items"} <= tables
    finally:
        conn = psycopg2.connect(**admin)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)')
        conn.close()


@pytest.mark.parametrize(
    "module", ["example", "notifications", "customer_notifications"]
)
def test_generated_project_passes_its_own_lint(tmp_path: Path, module: str) -> None:
    """The generated CI runs `ruff check .` — a fresh project must be clean."""
    import subprocess

    generate_project(
        "shop", tmp_path, with_batteries=["identity", "billing"], sample_module=module
    )
    proc = subprocess.run(
        [*_ruff_cmd(), "check", "--no-fix", "--no-cache", "."],
        cwd=tmp_path / "shop",
        capture_output=True,
        text=True,
    )
    if "No module named ruff" in proc.stderr:
        pytest.skip("ruff not installed")
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_generated_project_limits_function_complexity(tmp_path: Path) -> None:
    """A tangled function fails the generated gate, in module code but not tests."""
    import subprocess

    generate_project("shop", tmp_path, sample_module="orders")
    root = tmp_path / "shop"
    branches = "".join(f"    if value == {n}:\n        return {n}\n" for n in range(11))
    tangled = f"def tangled(value: int) -> int:\n{branches}    return value\n"
    module = root / "shop" / "modules" / "orders"
    (module / "tangled.py").write_text(tangled)
    (module / "tests" / "test_tangled.py").write_text(tangled)
    proc = subprocess.run(
        [*_ruff_cmd(), "check", "--no-fix", "--no-cache", "."],
        cwd=root,
        capture_output=True,
        text=True,
    )
    if "No module named ruff" in proc.stderr:
        pytest.skip("ruff not installed")
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "C901" in proc.stdout
    assert "orders/tangled.py" in proc.stdout
    assert "test_tangled.py" not in proc.stdout


def test_generated_app_activates_the_test_plugin(tmp_path: Path) -> None:
    """Apps get the harness from `-p sandloom.sdk.testing.plugin`, not conftests."""
    _copy_project("probe", tmp_path, sample_module="gadgets")
    root = tmp_path / "probe"
    assert '"-p", "sandloom.sdk.testing.plugin"' in _read(root, "pyproject.toml")
    assert not list(root.rglob("conftest.py"))


def test_generated_app_fails_on_deprecation_warnings(tmp_path: Path) -> None:
    """A generated app's suite turns DeprecationWarning into an error, so a
    deprecated framework call (e.g. a session passed to a contract method) is
    caught before the next release turns it into a TypeError."""
    _copy_project("probe", tmp_path)
    pyproject = _read(tmp_path / "probe", "pyproject.toml")
    assert 'filterwarnings = ["error::DeprecationWarning"]' in pyproject


@pytest.mark.integration
@pytest.mark.slow
def test_generated_project_passes_its_own_tests(
    tmp_path: Path, _project_worker: _ProjectWorker
) -> None:
    """`sandloom new` + `sandloom add module` -> the generated tests pass as generated.

    No conftest anywhere: the app's pytest addopts load the framework plugin,
    which loads .env.test, boots the composition root and serves the
    ``client`` / ``db`` fixtures to both modules' tests.

    Public API 1.0 after hand-off H1: the 1.0 sample module calls ``db()``
    and its routes are model E (no operation class); no failure is allowed —
    the suite is green as generated.
    """
    import os
    import uuid

    import psycopg2
    from sqlalchemy.engine import make_url

    from sandloom.core.cli import add
    from sandloom.core.testing.workers import worker_env_values

    env_test = worker_env_values(Path(__file__).resolve().parents[4] / ".env.test")
    test_env = {**env_test, **os.environ}
    test_url = str(test_env.get("DATABASE_URL") or "")
    if not test_url:
        pytest.skip("no test DATABASE_URL configured")
    base = make_url(test_url.replace("+asyncpg", ""))
    if base.get_backend_name() != "postgresql":
        pytest.skip("needs the Postgres test service")
    dbname = f"{base.database}_app_{uuid.uuid4().hex[:8]}"
    admin = {
        "host": base.host,
        "port": base.port,
        "user": base.username,
        "password": base.password,
        "dbname": base.database,
    }
    try:
        conn = psycopg2.connect(**admin)
    except psycopg2.OperationalError:
        pytest.skip("Postgres test service not reachable")
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(f'CREATE DATABASE "{dbname}"')
    conn.close()

    try:
        root = _copy_project("probe", tmp_path, sample_module="gadgets")
        add.add_module("widgets", add.layout(root))
        async_url = base.set(
            database=dbname, drivername="postgresql+asyncpg"
        ).render_as_string(hide_password=False)
        # Point the generated .env.test at the throwaway database + both modules.
        lines = []
        for line in _read(root, ".env.test").splitlines():
            key = line.split("=", 1)[0]
            if key == "DATABASE_URL":
                line = f"DATABASE_URL={async_url}"
            elif key == "INFRA":
                line = f"INFRA='{_nested_infra()}'"
            elif key == "SANDLOOM_MODULES":
                line = 'SANDLOOM_MODULES=["probe.modules.gadgets", "probe.modules.widgets"]'
            lines.append(line)
        (root / ".env.test").write_text("\n".join(lines) + "\n")
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("SANDLOOM_", "PYTEST_")) and k != "INFRA"
        }
        # The nested suite shares this run's Redis indexes: it runs as the
        # same owner (sandloom.core.testing.ownership), or it refuses them.
        from sandloom.core.testing.ownership import OWNER_ENV, current_owner

        env[OWNER_ENV] = current_owner()
        env.update(redis_free_infra_env())
        report = tmp_path / "report.xml"
        _code, out = _project_worker.run_pytest(
            root,
            env,
            ["-q", "-p", "no:cacheprovider", f"--junitxml={report}"],
            timeout=300,
        )
        # The junit report, read with a regex (it is our own pytest's output).
        cases = re.findall(
            r"<testcase (.*?)(?:/>|>(.*?)</testcase>)", report.read_text(), re.S
        )
        passed, failed = 0, []
        for attrs, body in cases:
            if "<failure" not in body and "<error" not in body:
                passed += 1
            else:
                failed.append(f"{attrs}: {body[:2000]}")
        assert not failed, "\n".join(failed) + out
        # 2 smoke tests and the 2 generated tests of each module (the sample
        # and widgets, both from `sandloom add module`).
        assert passed >= 6, out
    finally:
        conn = psycopg2.connect(**admin)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)')
        conn.close()


_DEV_TOKEN_ROUTE_TEST = '''"""A token ``sandloom dev token`` mints reaches the generated route."""

from pathlib import Path
from uuid import uuid4

import pytest


@pytest.mark.asyncio
async def test_a_dev_token_reaches_the_generated_route(client) -> None:
    from sandloom.core.auth.dev_token import mint_dev_token
    from sandloom.core.composition import load_composition_core

    core = load_composition_core(project_root=Path.cwd())
    token = mint_dev_token(core.claim_authorities, user_id=uuid4()).token
    headers = {"Authorization": f"Bearer {token}"}
    listed = await client.get("/api/v1/gadgets/items", headers=headers)
    assert listed.status_code == 200, listed.text
    created = await client.post(
        "/api/v1/gadgets/items", json={"title": "first"}, headers=headers
    )
    assert created.status_code == 201, created.text
'''


@pytest.mark.integration
@pytest.mark.slow
def test_a_dev_token_reaches_the_route_of_a_no_batteries_app(
    tmp_path: Path, _project_worker: _ProjectWorker
) -> None:
    """The acceptance of ``sandloom new --no-batteries``: the app as generated
    (its ``.env`` binds one tenant) and the token ``sandloom dev token`` mints
    for it (the mint of ``sandloom.core.auth.dev_token`` on the app's own claim
    policy, which assigns no tenant) answer 200 on the generated module's tenant
    route, through the app's real gates, in the app's own test run. The two
    tenancy lines are read from the generated ``.env`` and handed to the run as
    its environment, so a scaffold that stops writing them fails here (the
    default ``multi`` mode answers this token 400 ``tenant_required``)."""
    import os
    import uuid

    import psycopg2
    from sqlalchemy.engine import make_url

    from sandloom.core.testing.ownership import OWNER_ENV, current_owner
    from sandloom.core.testing.workers import worker_env_values

    env_test = worker_env_values(Path(__file__).resolve().parents[4] / ".env.test")
    test_url = str({**env_test, **os.environ}.get("DATABASE_URL") or "")
    if not test_url:
        pytest.skip("no test DATABASE_URL configured")
    base = make_url(test_url.replace("+asyncpg", ""))
    if base.get_backend_name() != "postgresql":
        pytest.skip("needs the Postgres test service")
    dbname = f"{base.database}_tok_{uuid.uuid4().hex[:8]}"
    admin = {
        "host": base.host,
        "port": base.port,
        "user": base.username,
        "password": base.password,
        "dbname": base.database,
    }
    try:
        conn = psycopg2.connect(**admin)
    except psycopg2.OperationalError:
        pytest.skip("Postgres test service not reachable")
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(f'CREATE DATABASE "{dbname}"')
    conn.close()

    try:
        root = _copy_project("probe", tmp_path, sample_module="gadgets")
        live = _live_lines(_read(root, ".env"))
        async_url = base.set(
            database=dbname, drivername="postgresql+asyncpg"
        ).render_as_string(hide_password=False)
        lines = []
        for line in _read(root, ".env.test").splitlines():
            key = line.split("=", 1)[0]
            if key == "DATABASE_URL":
                line = f"DATABASE_URL={async_url}"
            elif key == "INFRA":
                line = f"INFRA='{_nested_infra()}'"
            lines.append(line)
        (root / ".env.test").write_text("\n".join(lines) + "\n")
        (root / "tests" / "test_dev_token_route.py").write_text(_DEV_TOKEN_ROUTE_TEST)
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("SANDLOOM_", "PYTEST_")) and k != "INFRA"
        }
        env[OWNER_ENV] = current_owner()
        env.update(redis_free_infra_env())
        # What the app's own `.env` says, as the app would read it.
        env["TENANCY_MODE"] = live["TENANCY_MODE"]
        env["SINGLE_TENANT_ID"] = live["SINGLE_TENANT_ID"]
        code, out = _project_worker.run_pytest(
            root,
            env,
            ["-q", "-p", "no:cacheprovider", "tests/test_dev_token_route.py"],
            timeout=300,
        )
        assert code == 0, out
        assert "1 passed" in out, out
    finally:
        conn = psycopg2.connect(**admin)
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)')
        conn.close()


def beginner_table_names(agents: str) -> set[str]:
    """The names in the second column of the AGENTS.md beginner table (the rows
    after its ``| need | names ... |`` header)."""
    rows = agents.partition("| need | names")[2].splitlines()[1:]
    names: set[str] = set()
    for row in rows:
        if not row.startswith("|"):
            break
        if set(row) <= set("| -"):
            continue  # the `| --- | --- |` rule under the header
        names.update(re.findall(r"`(\w+)`", row.split("|")[2]))
    return names


def test_the_beginner_table_reader_sees_an_extra_and_a_missing_name() -> None:
    table = (
        "| need | names (`from sandloom.sdk import ...`) |\n| --- | --- |\n"
        "| a module | `define_module` |\n| refusals | `NotFound`, `Extra` |\n\n"
        "| later | `Other` |\n"
    )
    assert beginner_table_names(table) == {"define_module", "NotFound", "Extra"}
    assert beginner_table_names("no table\n") == set()


def test_generated_project_ships_the_agent_contract(tmp_path: Path) -> None:
    """``sandloom new`` writes the 1.0 agent map at the project root (and a
    CLAUDE.md importing it): the commands and the beginner names of
    ``sandloom.sdk``, the 5 test helpers and the ``client`` fixture; its modules
    inherit it instead of copying it."""
    import sandloom.sdk
    import sandloom.sdk.testing

    _copy_project("probe", tmp_path, sample_module="gadgets")
    root = tmp_path / "probe"
    agents = (root / "AGENTS.md").read_text()
    for command in ("sandloom add module", "sandloom migrate new", "sandloom test"):
        assert command in agents
    assert beginner_table_names(agents) == {
        *sandloom.sdk.__beginner__,
        *sandloom.sdk.testing.__beginner__,
        "client",
    }
    assert "probe/modules" in agents
    assert (root / "CLAUDE.md").read_text() == "@AGENTS.md\n"
    # One module-author contract covers every module, not a copy per module.
    contract = (root / "probe" / "modules" / "AGENTS.md").read_text()
    assert contract.startswith("<!-- sandloom:module-contract")
    assert (root / "probe" / "modules" / "CLAUDE.md").read_text() == "@AGENTS.md\n"
    assert not (root / "probe" / "modules" / "gadgets" / "AGENTS.md").exists()


def test_generated_project_ships_the_app_skills(tmp_path: Path) -> None:
    """``sandloom new`` writes the app's agent skills for Claude Code and other
    agents, rewritten for the app; the map names them in one line
    (ledger C-GEN-13)."""
    from sandloom.core.cli.skills import APP_SKILLS, DEFAULT_AGENTS, skill_dirs

    _copy_project("probe", tmp_path)
    root = tmp_path / "probe"
    agents = (root / "AGENTS.md").read_text()
    assert "sandloom graph <name> --hops 1" in agents
    assert "graph --module" not in agents
    for name in APP_SKILLS:
        assert name in agents
        for directory in skill_dirs(DEFAULT_AGENTS):
            text = (root / directory / name / "SKILL.md").read_text()
            assert text.startswith(f"---\nname: {name}\n")
            assert "<app>" not in text
            assert "backend/" not in text  # app paths, not the framework tree's
    gates = (root / ".claude/skills/sandloom-quality-gates/SKILL.md").read_text()
    assert "probe/shared/contracts" in gates
    assert "uv run sandloom test" in gates


def test_sandloom_add_skills_refreshes_an_existing_app(tmp_path: Path) -> None:
    from sandloom.core.cli.add import main as add_main

    _copy_project("probe", tmp_path)
    root = tmp_path / "probe"
    skill = root / ".agents/skills/sandloom-new-module/SKILL.md"
    original = skill.read_text()
    (root / ".claude/skills/sandloom-split-deploy/SKILL.md").unlink()
    assert add_main(["--root", str(root), "skills"]) == 0
    assert (root / ".claude/skills/sandloom-split-deploy/SKILL.md").is_file()
    skill.write_text(original + "\nmy note\n")
    assert add_main(["--root", str(root), "skills"]) == 1  # an edited file is kept
    assert skill.read_text().endswith("my note\n")
    assert add_main(["--root", str(root), "skills", "--force"]) == 0
    assert skill.read_text() == original


def test_sandloom_new_writes_the_folders_of_the_chosen_agents(tmp_path: Path) -> None:
    from sandloom.core.cli.skills import load_record

    generate_project("probe", tmp_path, agents=["claude", "kiro", "gemini"])
    root = tmp_path / "probe"
    assert (root / ".claude/skills/sandloom-new-module/SKILL.md").is_file()
    assert (root / ".kiro/skills/sandloom-new-module/SKILL.md").is_file()
    assert (root / ".agents/skills/sandloom-new-module/SKILL.md").is_file()  # gemini
    assert (root / "GEMINI.md").read_text() == "@AGENTS.md\n"
    agents, files = load_record(root)
    assert agents == ["claude", "gemini", "kiro"]
    assert "probe/modules/AGENTS.md" in files
    assert (
        "`.claude/skills`, `.agents/skills`, `.kiro/skills`"
        in (root / "AGENTS.md").read_text()
    )


def test_sandloom_add_skills_updates_what_it_wrote_and_keeps_edits(
    tmp_path: Path,
) -> None:
    """An upgrade changes a skill the framework wrote: it is replaced. A skill
    you edited is kept until ``--force``."""
    import hashlib
    import json

    from sandloom.core.cli.add import main as add_main
    from sandloom.core.cli.skills import RECORD

    _copy_project("probe", tmp_path)
    root = tmp_path / "probe"
    outdated = root / ".claude/skills/sandloom-new-module/SKILL.md"
    current = outdated.read_text()
    old = current + "\nfrom an earlier version\n"
    outdated.write_text(old)
    record = json.loads((root / RECORD).read_text())
    record["files"][".claude/skills/sandloom-new-module/SKILL.md"] = hashlib.sha256(
        old.encode()
    ).hexdigest()
    (root / RECORD).write_text(json.dumps(record))
    assert add_main(["--root", str(root), "skills"]) == 0
    assert outdated.read_text() == current


def test_sandloom_add_skills_adds_an_agent(tmp_path: Path) -> None:
    from sandloom.core.cli.add import main as add_main
    from sandloom.core.cli.skills import load_record

    generate_project("probe", tmp_path, agents=["claude"])
    root = tmp_path / "probe"
    assert not (root / ".agents").exists()
    assert add_main(["--root", str(root), "skills", "--agents", "claude,codex"]) == 0
    assert (root / ".agents/skills/sandloom-new-module/SKILL.md").is_file()
    assert load_record(root)[0] == ["claude", "codex"]
    # The recorded choice is the default next time.
    (root / ".agents/skills/sandloom-new-module/SKILL.md").unlink()
    assert add_main(["--root", str(root), "skills"]) == 0
    assert (root / ".agents/skills/sandloom-new-module/SKILL.md").is_file()


def test_agents_are_detected_and_asked() -> None:
    from sandloom.core.cli.skills import choose_agents, detect_agents

    def which(name: str) -> str | None:
        return "/usr/bin/codex" if name == "codex" else None

    found = detect_agents(which=which, home=Path("/nonexistent"))
    assert found == {"codex": "codex"}
    shown: list[str] = []
    answers = iter(["nope", "1, kiro"])
    chosen = choose_agents(
        None,
        None,
        interactive=True,
        detect=lambda: found,
        read=lambda _prompt: next(answers),
        write=shown.append,
    )
    assert chosen == ["claude", "kiro"]
    assert any("[x]" in line and "Codex" in line for line in shown)
    assert any("unknown agent" in line for line in shown)
    # Enter keeps the detected ones; without a terminal they are used as is.
    assert choose_agents(
        None, None, interactive=True, detect=lambda: found, read=lambda _p: ""
    ) == ["codex"]
    assert choose_agents(None, None, interactive=False, detect=lambda: {}) == [
        "claude",
        "codex",
    ]
    assert choose_agents(None, "kiro", interactive=False) == ["kiro"]


def test_an_unmarked_advanced_import_fails_the_app_gate(tmp_path: Path) -> None:
    """SANDLOOM-T009 holds in an application, not only in the framework's
    generators: the ``schema & deploy`` step of ``sandloom test`` reports it."""
    from sandloom.core.archcheck.manifest import load_rules
    from sandloom.core.testing.static_checks import beginner_tier_problems

    _copy_project("probe", tmp_path, sample_module="gadgets")
    root = tmp_path / "probe"
    rules = load_rules(root / "architecture_rules.yml")
    services = root / "probe" / "modules" / "gadgets" / "services.py"
    assert beginner_tier_problems(rules) == []
    services.write_text(
        services.read_text() + "\nfrom sandloom.sdk.web import DbSession\n"
    )
    problems = beginner_tier_problems(rules)
    assert len(problems) == 1
    assert "probe/modules/gadgets/services.py:" in problems[0]
    assert "DbSession" in problems[0] and "SANDLOOM-T009" in problems[0]
    services.write_text(
        services.read_text().replace(
            "import DbSession", "import DbSession  # sandloom: advanced a typed dep"
        )
    )
    assert beginner_tier_problems(rules) == []


_UNMIGRATED_MODEL = '''"""A model added without a revision."""

import uuid

from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from sandloom.sdk import Base, new_id


class GadgetsTag(Base):
    __tablename__ = "gadgets_tags"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    label: Mapped[str] = mapped_column(String(40))
'''


_PROJECT_WORKER = """\
import contextlib, importlib, io, json, os, signal, sys, traceback

# Pre-import heavy side-effect-free dependencies once (no settings, composition,
# testing plugin, sockets, or threads).
for _mod in (
    "sqlalchemy",
    "sqlalchemy.orm",
    "sqlalchemy.ext.asyncio",
    "alembic",
    "alembic.command",
    "alembic.config",
    "pydantic",
    "pydantic_settings",
    "fastapi",
    "starlette",
    "httpx",
    "psycopg2",
    "pytest",
    "click",
    "yaml",
    "cryptography",
    "itsdangerous",
    "sandloom.core.archcheck",
    "sandloom.core.observability.log_level",
):
    with contextlib.suppress(ImportError):
        importlib.import_module(_mod)

for _forbidden in (
    "sandloom.core.config.settings",
    "sandloom.core.composition",
    "sandloom.core.testing.plugin",
):
    assert _forbidden not in sys.modules, f"{_forbidden} leaked into fork server"


def _run_commands(commands):
    results = []
    for mod_name, *args in commands:
        mod = importlib.import_module(mod_name)
        buf = io.StringIO()
        code = 0
        try:
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                ret = mod.main(args)
            if isinstance(ret, int):
                code = ret
        except SystemExit as exc:
            if isinstance(exc.code, int):
                code = exc.code
            elif exc.code is not None:
                buf.write(str(exc.code))
                code = 1
        results.append([code, buf.getvalue()])
    return results


def _run_migrate(args):
    from sandloom.core.observability import log_level

    log_level.request_default("WARNING")
    mod = importlib.import_module("sandloom.core.cli.migrate")
    buf = io.StringIO()
    code = 0
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            ret = mod.main(args)
        if isinstance(ret, int):
            code = ret
    except SystemExit as exc:
        if isinstance(exc.code, int):
            code = exc.code
        elif exc.code is not None:
            buf.write(str(exc.code))
            code = 1
    return [code, buf.getvalue()]


def _run_pytest(args):
    import pytest

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        code = int(pytest.main(args))
    return [code, buf.getvalue()]


_HANDLERS = {
    "commands": lambda req: _run_commands(req["commands"]),
    "migrate": lambda req: _run_migrate(req["args"]),
    "pytest": lambda req: _run_pytest(req["args"]),
}

for _line in sys.stdin:
    req = json.loads(_line)
    r_fd, w_fd = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(r_fd)
        try:
            timeout = int(req.get("timeout") or 0)
            if timeout > 0 and hasattr(signal, "alarm"):
                signal.alarm(timeout)
            os.environ.clear()
            os.environ.update(req["env"])
            root = req["cwd"]
            os.chdir(root)
            if root not in sys.path:
                sys.path.insert(0, root)
            payload = {"ok": True, "result": _HANDLERS[req["kind"]](req)}
        except BaseException:
            payload = {"ok": False, "error": traceback.format_exc()}
        data = json.dumps(payload).encode()
        view = memoryview(data)
        while view:
            written = os.write(w_fd, view)
            view = view[written:]
        os.close(w_fd)
        os._exit(0)
    os.close(w_fd)
    chunks = []
    while True:
        chunk = os.read(r_fd, 65536)
        if not chunk:
            break
        chunks.append(chunk)
    os.close(r_fd)
    _, status = os.waitpid(pid, 0)
    raw = b"".join(chunks)
    if not raw:
        resp = {
            "ok": False,
            "error": f"forked child exited without response (status={status})",
        }
    else:
        resp = json.loads(raw)
    sys.stdout.write(json.dumps(resp) + "\\n")
    sys.stdout.flush()
"""


_BATCH_RUNNER = """\
import contextlib, importlib, io, json, sys
commands = json.loads(sys.argv[1])
results = []
for mod_name, *args in commands:
    mod = importlib.import_module(mod_name)
    buf = io.StringIO()
    code = 0
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            ret = mod.main(args)
        if isinstance(ret, int):
            code = ret
    except SystemExit as exc:
        if isinstance(exc.code, int):
            code = exc.code
        elif exc.code is not None:
            buf.write(str(exc.code))
            code = 1
    results.append([code, buf.getvalue()])
print("__BATCH__" + json.dumps(results))
"""


class _ProjectWorker:
    """Lazily spawned helper subprocess that pre-imports heavy libraries once
    and executes each isolated app CLI/pytest invocation in a forked child
    (falling back to ``subprocess.run`` where ``os.fork`` is unavailable)."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen[str] | None = None

    def _ensure_started(self) -> subprocess.Popen[str]:
        if self._proc is None or self._proc.poll() is not None:
            self._proc = subprocess.Popen(
                [sys.executable, "-c", _PROJECT_WORKER],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
        return self._proc

    def _call(self, req: dict[str, Any]) -> Any:
        proc = self._ensure_started()
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(json.dumps(req) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        if not line:
            stderr = proc.stderr.read() if proc.stderr is not None else ""
            self.close()
            raise RuntimeError(f"project worker exited unexpectedly:\n{stderr}")
        resp = json.loads(line)
        if not resp["ok"]:
            raise AssertionError(resp["error"])
        return resp["result"]

    def run_commands(
        self,
        root: Path,
        env: dict[str, str],
        commands: list[tuple[str, ...]],
        *,
        timeout: int = 120,
    ) -> list[tuple[int, str]]:
        if not hasattr(os, "fork"):
            proc = subprocess.run(
                [sys.executable, "-c", _BATCH_RUNNER, json.dumps(commands)],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            assert "__BATCH__" in proc.stdout, proc.stdout + proc.stderr
            payload = proc.stdout.rsplit("__BATCH__", 1)[1]
            return [(int(code), str(out)) for code, out in json.loads(payload)]
        raw = self._call(
            {
                "kind": "commands",
                "cwd": str(root),
                "env": env,
                "commands": commands,
                "timeout": timeout,
            }
        )
        return [(int(code), str(out)) for code, out in raw]

    def run_migrate(
        self,
        root: Path,
        env: dict[str, str],
        args: list[str],
        *,
        timeout: int = 180,
    ) -> tuple[int, str]:
        if not hasattr(os, "fork"):
            proc = subprocess.run(
                [sys.executable, "-m", "sandloom.core.cli.migrate", *args],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            return proc.returncode, proc.stdout + proc.stderr
        code, out = self._call(
            {
                "kind": "migrate",
                "cwd": str(root),
                "env": env,
                "args": args,
                "timeout": timeout,
            }
        )
        return int(code), str(out)

    def run_pytest(
        self,
        root: Path,
        env: dict[str, str],
        args: list[str],
        *,
        timeout: int = 300,
    ) -> tuple[int, str]:
        if not hasattr(os, "fork"):
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", *args],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            return proc.returncode, proc.stdout + proc.stderr
        code, out = self._call(
            {
                "kind": "pytest",
                "cwd": str(root),
                "env": env,
                "args": args,
                "timeout": timeout,
            }
        )
        return int(code), str(out)

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        if proc.stdin is not None:
            proc.stdin.close()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


@pytest.fixture(scope="module")
def _project_worker() -> Iterator[_ProjectWorker]:
    """Module-scoped fork server shared by tests that run CLI/pytest against
    generated apps."""
    worker = _ProjectWorker()
    try:
        yield worker
    finally:
        worker.close()


def _app_commands(
    worker: _ProjectWorker,
    root: Path,
    database_url: str,
    commands: list[tuple[str, ...]],
) -> list[tuple[int, str]]:
    """Run multiple ``<module>.main(args)`` calls in one isolated child process
    on ``database_url`` (no database or Redis is reached: the static steps
    only read the URL)."""
    from sandloom.core.cli.stack_files import infra_json

    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "PYTHONPATH": str(root),
        "ENVIRONMENT": "test",
        "DATABASE_URL": database_url,
        "JWT_SECRET": "test-only-not-a-secret-0123456789abcdef0123",
        "SANDLOOM_COMPOSITION_ROOT": "probe.asgi",
        # One url per Redis instance, on a closed port: nothing connects.
        "INFRA": json.dumps(
            {
                **json.loads(
                    infra_json("redis://127.0.0.1:9/0", "redis://127.0.0.1:9/1")
                ),
                **json.loads(redis_free_infra_env().get("INFRA", "{}")),
            }
        ),
    }
    return worker.run_commands(root, env, commands, timeout=120)


def test_a_model_change_on_sqlite_passes_the_chain_checks_with_a_skip(
    tmp_path: Path, _project_worker: _ProjectWorker
) -> None:
    """An app on SQLite cannot write a revision (``sandloom migrate new``
    refuses, SANDLOOM-B028): its ``sandloom test`` chain steps skip, saying
    the chain is owed on PostgreSQL before production. The same app on
    PostgreSQL fails SANDLOOM-T002 for the model without a revision."""
    _copy_project("probe", tmp_path, sample_module="gadgets")
    root = tmp_path / "probe"
    models = root / "probe" / "modules" / "gadgets" / "models"
    (models / "tag.py").write_text(_UNMIGRATED_MODEL)
    sqlite = f"sqlite+aiosqlite:///{tmp_path}/probe_test.db"
    postgresql = "postgresql+asyncpg://u:p@127.0.0.1:9/probe_test"
    static = ("sandloom.core.testing.static_checks", "--root", str(root))
    migrate = "sandloom.core.cli.migrate"

    (code, out), (drift_code, drift_out) = _app_commands(
        _project_worker, root, sqlite, [static, (migrate, "drift")]
    )
    assert code == 0, out
    assert "migration chains (SANDLOOM-T002): coverage and ownership skipped" in out
    assert "SANDLOOM-B029" in out and "before production" in out, out
    assert "schema & deploy: OK (migration chains skipped)" in out, out
    assert "gadgets_tags" not in out, out

    assert drift_code == 0, drift_out
    assert "migration drift: skipped" in drift_out and "SANDLOOM-B029" in drift_out, (
        drift_out
    )

    pg_results = _app_commands(
        _project_worker,
        root,
        postgresql,
        [
            static,
            (migrate, "upgrade-all", "--apply"),
            (migrate, "upgrade-all"),
            (migrate, "upgrade-core", "--apply"),
        ],
    )
    code, out = pg_results[0]
    assert code == 1, out
    assert "table gadgets_tags is not created by its owning chain" in out, out
    assert "SANDLOOM-T002" in out and "skipped" not in out, out

    # The deploy gate: the chains are applied only once they create every
    # model's table; the refusal comes before any database is reached.
    for code, out in pg_results[1:3]:
        assert code == 1, out
        assert "the migration chains do not create what the models declare" in out
        assert "[SANDLOOM-T002]; nothing was applied" in out, out
        assert "table gadgets_tags is not created" in out, out
        assert 'sandloom migrate new gadgets "<message>"' in out, out
        assert "cannot reach" not in out, out
    # the core chain covers its own tables: upgrade-core goes on (to the
    # unreachable database)
    code, out = pg_results[3]
    assert "SANDLOOM-T002" not in out and "cannot reach" in out, out
    (models / "tag.py").unlink()
    ((code, out),) = _app_commands(
        _project_worker, root, postgresql, [(migrate, "upgrade-all", "--apply")]
    )
    assert "SANDLOOM-T002" not in out and "cannot reach" in out, out
