"""Raw SQL without lifting the tenant guard (SANDLOOM-C015, ``scoped_text()``).

Verifies that:
- ``unsafe-tenant-sql`` (SANDLOOM-C015) distinguishes raw SQL on global tables
  (passes without ``unscoped()``) from raw SQL that names a ``TenantScoped``
  table or is dynamic / unreadable (still refused outside ``unscoped()``);
- ``scoped_text()`` is admitted by C015 without ``unscoped()``, fails closed
  without a bound tenant, requires its tenant bind placeholder in the SQL,
  rejects overriding the tenant parameter, and is verified at the cursor by
  :func:`sandloom.core.tenant.check_tenant_reach`.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Integer, String, create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from sandloom.core.archcheck import analyzers, load_rules, run_checks
from sandloom.core.archcheck.manifest import ArchRules
from sandloom.core.archcheck.runner import Violation
from sandloom.core.tenant import (
    MissingTenantError,
    TenantScoped,
    UnsafeTenantOperationError,
    bind_tenant,
    check_tenant_reach,
    install_reach_recorder,
    unscoped,
)


def _write_app(
    root: Path,
    modules: dict[str, dict[str, str]],
) -> ArchRules:
    pkg = root / "app" / "modules"
    pkg.mkdir(parents=True, exist_ok=True)
    (root / "app" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    for mod, files in modules.items():
        mod_dir = pkg / mod
        mod_dir.mkdir(parents=True, exist_ok=True)
        (mod_dir / "__init__.py").write_text("", encoding="utf-8")
        for rel, content in files.items():
            target = mod_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
    manifest = root / "architecture_rules.yml"
    manifest.write_text(
        "modules_path: app/modules\nmodules_package: app.modules\n",
        encoding="utf-8",
    )
    return load_rules(manifest)


def _c015_violations(rules: ArchRules) -> list[Violation]:
    return run_checks(rules, only=["unsafe-tenant-sql"])


_TENANT_AND_GLOBAL_MODELS = """\
from sandloom.sdk import Base, TenantScoped
from sqlalchemy.orm import Mapped, mapped_column


class Order(TenantScoped, Base):
    __tablename__ = "orders"
    id: Mapped[int] = mapped_column(primary_key=True)


class Country(Base):
    __tablename__ = "countries"
    code: Mapped[str] = mapped_column(primary_key=True)
"""


def test_c015_allows_raw_sql_naming_only_global_tables(tmp_path: Path) -> None:
    rules = _write_app(
        tmp_path,
        {
            "reporting": {
                "models.py": _TENANT_AND_GLOBAL_MODELS,
                "service.py": (
                    "from sqlalchemy import text\n\n"
                    "async def top_countries(db):\n"
                    "    stmt = text(\n"
                    '        "WITH ranked AS ("\n'
                    '        "  SELECT code, ROW_NUMBER() OVER (ORDER BY code) AS rn "\n'
                    '        "  FROM countries"\n'
                    '        ") SELECT code, rn FROM ranked"\n'
                    "    )\n"
                    "    return await db.execute(stmt)\n"
                ),
            }
        },
    )
    assert _c015_violations(rules) == []


def test_c015_allows_module_constant_sql_naming_only_global_tables(
    tmp_path: Path,
) -> None:
    rules = _write_app(
        tmp_path,
        {
            "reporting": {
                "models.py": _TENANT_AND_GLOBAL_MODELS,
                "service.py": (
                    "from sqlalchemy import text\n\n"
                    '_COUNTRY_CTE = "WITH c AS (SELECT code FROM countries) SELECT * FROM c"\n\n'
                    "async def report(db):\n"
                    "    return await db.execute(text(_COUNTRY_CTE))\n"
                ),
            }
        },
    )
    assert _c015_violations(rules) == []


@pytest.mark.parametrize(
    "sql",
    [
        '"SELECT * FROM orders"',
        '"SELECT * FROM PUBLIC.ORDERS"',
        '"SELECT * FROM \\"orders\\""',
        '"WITH r AS (SELECT id FROM orders) SELECT * FROM r"',
        '"""SELECT * FROM U&"\\006frders" """',
    ],
)
def test_c015_flags_raw_sql_naming_tenant_table(tmp_path: Path, sql: str) -> None:
    rules = _write_app(
        tmp_path,
        {
            "reporting": {
                "models.py": _TENANT_AND_GLOBAL_MODELS,
                "service.py": (
                    "from sqlalchemy import text\n\n"
                    "async def report(db):\n"
                    f"    return await db.execute(text({sql}))\n"
                ),
            }
        },
    )
    violations = _c015_violations(rules)
    assert len(violations) == 1
    assert violations[0].rule == "unsafe-tenant-sql"
    assert "scoped_text()" in violations[0].detail


def test_c015_flags_module_constant_sql_naming_tenant_table(tmp_path: Path) -> None:
    rules = _write_app(
        tmp_path,
        {
            "reporting": {
                "models.py": _TENANT_AND_GLOBAL_MODELS,
                "service.py": (
                    "from sqlalchemy import text\n\n"
                    '_ORDERS_SQL = "SELECT * FROM orders"\n\n'
                    "async def report(db):\n"
                    "    return await db.execute(text(_ORDERS_SQL))\n"
                ),
            }
        },
    )
    violations = _c015_violations(rules)
    assert len(violations) == 1
    assert "orders" in violations[0].detail


def test_c015_flags_dynamic_raw_sql(tmp_path: Path) -> None:
    rules = _write_app(
        tmp_path,
        {
            "reporting": {
                "models.py": _TENANT_AND_GLOBAL_MODELS,
                "service.py": (
                    "from sqlalchemy import text\n\n"
                    "async def report(db, table_name: str):\n"
                    '    return await db.execute(text(f"SELECT * FROM {table_name}"))\n'
                ),
            }
        },
    )
    violations = _c015_violations(rules)
    assert len(violations) == 1
    assert "scoped_text()" in violations[0].detail


def test_c015_allows_scoped_text_on_tenant_table_without_unscoped(
    tmp_path: Path,
) -> None:
    rules = _write_app(
        tmp_path,
        {
            "reporting": {
                "models.py": _TENANT_AND_GLOBAL_MODELS,
                "service.py": (
                    "from sandloom.sdk.tenant import scoped_text\n\n"
                    "async def report(db):\n"
                    "    stmt = scoped_text(\n"
                    '        "WITH ranked AS ("\n'
                    '        "  SELECT id, ROW_NUMBER() OVER (ORDER BY id) AS rn "\n'
                    '        "  FROM orders WHERE tenant_id = :tenant_id"\n'
                    '        ") SELECT id, rn FROM ranked"\n'
                    "    )\n"
                    "    return await db.execute(stmt)\n"
                ),
            }
        },
    )
    assert _c015_violations(rules) == []


def test_c015_still_flags_exec_driver_sql_and_dunder_table_even_on_global(
    tmp_path: Path,
) -> None:
    rules = _write_app(
        tmp_path,
        {
            "reporting": {
                "models.py": _TENANT_AND_GLOBAL_MODELS,
                "service.py": (
                    "async def bad(db, Country):\n"
                    '    await db.exec_driver_sql("SELECT * FROM countries")\n'
                    "    return Country.__table__\n"
                ),
            }
        },
    )
    violations = _c015_violations(rules)
    assert len(violations) == 2


def test_c015_catches_cross_module_and_cross_file_mixin_tenant_tables(
    tmp_path: Path,
) -> None:
    rules = _write_app(
        tmp_path,
        {
            "billing_mod": {
                "mixins.py": (
                    "from sandloom.sdk import TenantScoped\n\n"
                    "class OwnedMixin(TenantScoped):\n"
                    "    pass\n"
                ),
                "models.py": (
                    "from sandloom.sdk import Base\n"
                    "from .mixins import OwnedMixin\n\n"
                    "class Invoice(OwnedMixin, Base):\n"
                    '    __tablename__ = "invoices"\n'
                ),
            },
            "analytics": {
                "service.py": (
                    "from sqlalchemy import text\n\n"
                    "async def leak(db):\n"
                    '    return await db.execute(text("SELECT * FROM invoices"))\n'
                ),
            },
        },
    )
    violations = _c015_violations(rules)
    assert len(violations) == 1
    assert "invoices" in violations[0].detail


def test_c015_literal_column_checked_against_tenant_tables(tmp_path: Path) -> None:
    source = tmp_path / "service.py"
    source.write_text(
        "from sqlalchemy import literal_column\n\n"
        "def ok():\n"
        "    return literal_column('ROW_NUMBER() OVER ()')\n\n"
        "def bad():\n"
        "    return literal_column('(SELECT count(*) FROM orders)')\n",
        encoding="utf-8",
    )
    found = analyzers.find_unsafe_tenant_sql(
        source, tenant_tables=frozenset({"orders"})
    )
    assert len(found) == 1
    assert "Line 7" in found[0]
    assert "orders" in found[0]


# --------------------------------------------------------------------------- #
# scoped_text() unit + runtime cursor guard tests
# --------------------------------------------------------------------------- #


def test_scoped_text_exported_from_sdk_and_core() -> None:
    from sandloom.core import tenant as core_tenant
    from sandloom.sdk import tenant as sdk_tenant

    assert sdk_tenant.scoped_text is core_tenant.scoped_text
    assert "scoped_text" in sdk_tenant.__all__
    assert "scoped_text" in core_tenant.__all__


def test_scoped_text_fails_closed_without_bound_tenant() -> None:
    from sandloom.sdk.tenant import scoped_text

    with pytest.raises(MissingTenantError):
        scoped_text("SELECT * FROM orders WHERE tenant_id = :tenant_id")


def test_scoped_text_requires_placeholder_in_sql() -> None:
    from sandloom.sdk.tenant import scoped_text

    tid = uuid.uuid4()
    with bind_tenant(tid):
        with pytest.raises(UnsafeTenantOperationError, match=":tenant_id"):
            scoped_text("SELECT * FROM orders")
        with pytest.raises(UnsafeTenantOperationError, match=":org_id"):
            scoped_text(
                "SELECT * FROM orders WHERE tenant_id = :tenant_id", param="org_id"
            )


def test_scoped_text_rejects_tenant_param_in_kwargs() -> None:
    from sandloom.sdk.tenant import scoped_text

    tid = uuid.uuid4()
    other = uuid.uuid4()
    with bind_tenant(tid):
        with pytest.raises(UnsafeTenantOperationError, match="tenant_id"):
            scoped_text(
                "SELECT * FROM orders WHERE tenant_id = :tenant_id",
                tenant_id=other,
            )


class _ReportBase(DeclarativeBase):
    pass


class _ScopedItem(TenantScoped, _ReportBase):
    __tablename__ = "raw_sql_scoped_items"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(64), nullable=False)


class _GlobalCode(_ReportBase):
    __tablename__ = "raw_sql_global_codes"
    code: Mapped[str] = mapped_column(String(32), primary_key=True)


def _guarded_sqlite_engine() -> Any:
    engine = create_engine("sqlite:///:memory:")
    install_reach_recorder(engine.dialect)

    @event.listens_for(engine, "before_cursor_execute")
    def _guard(
        _conn: Any,
        _cursor: Any,
        _statement: str,
        _parameters: Any,
        context: Any,
        _executemany: bool,
    ) -> None:
        if context is not None and context.compiled is not None:
            check_tenant_reach(context, context.compiled)

    with unscoped():
        _ReportBase.metadata.create_all(engine)
    return engine


def test_scoped_text_runtime_cte_and_cursor_guard() -> None:
    from sandloom.sdk.tenant import scoped_text

    engine = _guarded_sqlite_engine()
    tenant_a = uuid.uuid4()
    tenant_b = uuid.uuid4()

    with Session(engine) as session:
        with bind_tenant(tenant_a):
            session.add(_ScopedItem(id=1, title="alpha"))
            session.add(_ScopedItem(id=2, title="beta"))
            session.add(_GlobalCode(code="US"))
            session.commit()
        with bind_tenant(tenant_b):
            session.add(_ScopedItem(id=3, title="gamma"))
            session.commit()

        # Global table text() passes without unscoped()
        codes = (
            session.execute(text("SELECT code FROM raw_sql_global_codes"))
            .scalars()
            .all()
        )
        assert codes == ["US"]

        # scoped_text() with CTE + window function runs without unscoped()
        with bind_tenant(tenant_a):
            stmt = scoped_text(
                "WITH ranked AS ("
                "  SELECT id, title, ROW_NUMBER() OVER (ORDER BY title) AS rn "
                "  FROM raw_sql_scoped_items "
                "  WHERE tenant_id = :tenant_id AND title != :excluded"
                ") SELECT id, title, rn FROM ranked ORDER BY rn",
                excluded="beta",
            )
            rows = session.execute(stmt).all()
            assert rows == [(1, "alpha", 1)]

            # Custom parameter name works too
            custom = scoped_text(
                "SELECT title FROM raw_sql_scoped_items WHERE tenant_id = :tid ORDER BY id",
                param="tid",
            )
            assert session.execute(custom).scalars().all() == ["alpha", "beta"]

            # .columns(...) on scoped_text works
            typed = scoped_text(
                "SELECT id, title FROM raw_sql_scoped_items WHERE tenant_id = :tenant_id ORDER BY id"
            ).columns(id=Integer, title=String)
            assert session.execute(typed).all() == [(1, "alpha"), (2, "beta")]

            # Overriding :tenant_id in execute() parameters is refused
            with pytest.raises(UnsafeTenantOperationError):
                session.execute(stmt, {"tenant_id": tenant_b})

        # Reusing tenant_a's scoped_text under tenant_b is refused at the cursor
        with bind_tenant(tenant_b):
            with pytest.raises(UnsafeTenantOperationError):
                session.execute(stmt)

        # Executing tenant_a's scoped_text with no tenant bound is refused
        with pytest.raises(MissingTenantError):
            session.execute(stmt)

        # Bare connection execution (bypassing do_orm_execute) also enforces cursor guard
        with engine.connect() as conn:
            with bind_tenant(tenant_a):
                conn_stmt = scoped_text(
                    "SELECT title FROM raw_sql_scoped_items WHERE tenant_id = :tenant_id ORDER BY id"
                )
                assert conn.execute(conn_stmt).scalars().all() == ["alpha", "beta"]
                with pytest.raises(UnsafeTenantOperationError):
                    conn.execute(conn_stmt, {"tenant_id": tenant_b})
            with bind_tenant(tenant_b):
                with pytest.raises(UnsafeTenantOperationError):
                    conn.execute(conn_stmt)
