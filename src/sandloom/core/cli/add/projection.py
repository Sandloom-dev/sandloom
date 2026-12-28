"""``sandloom add projection`` — scaffold a projection, row model and migration."""

from __future__ import annotations

import ast
import json
from pathlib import Path

from sandloom.core.cli.migrate_checks import RLS_IMPORT, next_revision

from .layout import (
    GeneratorError,
    Layout,
    _check_name,
    _require_module,
    _rls_block,
    _write,
    camel,
)


def _chain_head(versions: Path) -> str | None:
    revisions: dict[str, str | None] = {}
    for py in sorted(versions.glob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        values: dict[str, object] = {}
        for node in tree.body:
            if isinstance(node, ast.AnnAssign | ast.Assign) and node.value is not None:
                target = (
                    node.target if isinstance(node, ast.AnnAssign) else node.targets[0]
                )
                if isinstance(target, ast.Name) and isinstance(
                    node.value, ast.Constant
                ):
                    values[target.id] = node.value.value
        rev = values.get("revision")
        if isinstance(rev, str):
            down = values.get("down_revision")
            revisions[rev] = down if isinstance(down, str) else None
    referenced = set(revisions.values())
    heads = [r for r in revisions if r not in referenced]
    if len(heads) > 1:
        raise GeneratorError(f"{versions} has several heads {heads}: merge them first")
    return heads[0] if heads else None


def add_projection(module: str, name: str, where: Layout) -> list[Path]:
    """``sandloom add projection <m> <name>``: a projection of the module's own
    ``<name>.saved`` / ``<name>.deleted`` events, its row model and the
    migration that creates its table."""
    directory = _require_module(where, module)
    _check_name(name, "the projection name")
    cls = camel(name)
    table = f"{module}_{name}_rows"
    rows = f'''"""Rows of the {module}.{name} projection (a read model)."""

import uuid
from datetime import datetime

from sqlalchemy import Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from sandloom.sdk import Base, TenantScoped, UtcDateTime


class {cls}Row(TenantScoped, Base):
    __tablename__ = "{table}"

    {name}_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), nullable=True)
'''
    projection = f'''"""The {module}.{name} projection.

Full-state events of one aggregate, versioned tombstones, one owning group
per column.
"""

from uuid import UUID

from sandloom.sdk import Event
from sandloom.sdk.projections import (
    Projection,
    SourceGroup,
    full_state,
    tombstone,
)

from .models.{name}_row import {cls}Row


class {cls}Saved(Event, channel="{module}.{name}.saved.v1"):
    {name}_id: UUID
    tenant_id: UUID
    title: str
    version: int


class {cls}Deleted(Event, channel="{module}.{name}.deleted.v1"):
    {name}_id: UUID
    tenant_id: UUID
    version: int


{name.upper()} = Projection(
    "{module}.{name}",
    key=("tenant_id", "{name}_id"),
    model={cls}Row,
    groups=[
        SourceGroup(
            events={{
                {cls}Saved: full_state(lambda e: {{"title": e.title}}),
                {cls}Deleted: tombstone(lambda e: {{}}),
            }},
            aggregate_key="{name}_id",
            version_field="version",
            version_column="version",
            owns=("title",),
        )
    ],
)
'''
    versions = directory / "migrations" / "versions"
    head = _chain_head(versions) if versions.is_dir() else None
    revision = next_revision(versions, module)
    up_rls, down_rls = _rls_block(table)
    migration = f'''"""{module}.{name} projection table (by `sandloom add projection`)

Revision ID: {revision}
Revises: {head or ""}
Create Date: generated

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

{RLS_IMPORT}

revision: str = "{revision}"
down_revision: str | Sequence[str] | None = {json.dumps(head) if head else "None"}
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "{table}",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("{name}_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=True),
        sa.Column("version", sa.Integer(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("tenant_id", "{name}_id"),
    )
    op.create_index(op.f("ix_{table}_tenant_id"), "{table}", ["tenant_id"])
{up_rls}

def downgrade() -> None:
{down_rls}    op.drop_index(op.f("ix_{table}_tenant_id"), table_name="{table}")
    op.drop_table("{table}")
'''
    if not (directory / "models").is_dir():
        raise GeneratorError(
            f"{directory}/models is not a package: move the module's tables into "
            "models/ (as `sandloom add module` lays them out), then re-run"
        )
    created = [
        _write(directory / "models" / f"{name}_row.py", rows),
        _write(directory / "projections.py", projection),
        _write(versions / f"{revision}_{name}_projection.py", migration),
    ]
    return created
