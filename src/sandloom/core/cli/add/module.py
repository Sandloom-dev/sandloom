"""``sandloom add module`` — scaffold a new business module package."""

from __future__ import annotations

from pathlib import Path

from sandloom.core.cli.migrate_checks import RLS_IMPORT
from sandloom.core.cli.scaffold_wiring import (
    FRAMEWORK_TREE_CONFTEST,
    contract_inherited,
    module_contract,
    wire_module,
)

from .layout import (
    _LINE,
    GeneratorError,
    Layout,
    _call,
    _check_name,
    _import_line,
    _rls_block,
    _write,
    camel,
)


def _plural(word: str) -> str:
    """``word`` in the plural: ``item`` -> ``items``, ``category`` ->
    ``categories``, ``box`` -> ``boxes``."""
    if word.endswith(("s", "x", "z", "ch", "sh")):
        return f"{word}es"
    if word.endswith("y") and word[-2:-1] not in ("a", "e", "i", "o", "u"):
        return f"{word[:-1]}ies"
    return f"{word}s"


def _select_query(model: str) -> str:
    """The list query of the example service, laid out the way ruff format does:
    one line, then in parentheses, then one call of the chain per line."""
    chain = f"sa.select({model}).order_by(newest, tie).limit(limit)"
    if len(f"    query = {chain}") <= _LINE:
        return f"    query = {chain}"
    if len(f"        {chain}") <= _LINE:
        return f"    query = (\n        {chain}\n    )"
    return (
        f"    query = (\n        sa.select({model})\n"
        "        .order_by(newest, tie)\n        .limit(limit)\n    )"
    )


def _settings_py(name: str) -> str:
    """The module's ``settings.py`` (``add module --settings``)."""
    page_size = _call(
        "    default_page_size: int = Field",
        f'default=20, ge=1, le=100, alias="{name.upper()}_DEFAULT_PAGE_SIZE"',
    )
    return f'''"""Settings for the {name} module.

Keep environment aliases prefixed with ``{name.upper()}_``.
Read validated settings at runtime with ``settings_of({camel(name)}Settings)``
from ``sandloom.sdk.module``.
"""

from pydantic import BaseModel, Field


class {camel(name)}Settings(BaseModel):
{page_size}
'''


def _chain_files(name: str, *, with_settings: bool) -> dict[str, str]:
    """What every module has, with or without an example entity: the package,
    its tables package, its own migration chain and the test that keeps the
    chain and the models equal."""
    cls = camel(name)
    files: dict[str, str] = {}
    settings_import = ""
    settings_argument = ""
    if with_settings:
        files["settings.py"] = _settings_py(name)
        settings_import = f"from .settings import {cls}Settings\n\n"
        settings_argument = f", settings={cls}Settings"
    register = _call(
        "register = define_module", f'__name__, version="0.1.0"{settings_argument}'
    )
    files["__init__.py"] = f'''"""The {name} module.

Everything it declares is discovered: routes in ``api.py``, events in
``events.py``, tables in ``models/``. It talks to other modules only through
events and contracts.
"""

from sandloom.sdk import define_module

{settings_import}{register}
'''
    files["models/__init__.py"] = f'''"""The {name} tables.

Every module of this package is imported (the app and the migration chain walk
it), so a new ``models/<x>.py`` joins the module's tables and its migration
chain.

Table names start with ``{name}_``.
Rows of other modules are referenced by UUID, never by a foreign key.
"""
'''
    files[
        "migrations/env.py"
    ] = '''"""The module's own migration chain (tables of ``models/``)."""

from sandloom.sdk.migrations import run_module_migrations  # sandloom: advanced chain

run_module_migrations(__file__)
'''
    files["migrations/script.py.mako"] = _MAKO
    files["tests/__init__.py"] = ""
    files["tests/test_migrations.py"] = f'''\
"""The chain at head builds the schema the models declare.

A test database on SQLite takes its schema from the models and runs no chain;
on PostgreSQL this compares the two (it skips on SQLite). A model change
without its revision fails here: ``sandloom migrate new {name} "<message>"``.
"""

import pytest

from sandloom.sdk.testing import (  # sandloom: advanced migrations gate
    assert_migrations_match_models,
)

pytestmark = pytest.mark.integration


def test_migrations_match_models() -> None:
    assert_migrations_match_models("{name}")
'''
    return files


def _empty_files(name: str, *, with_settings: bool) -> dict[str, str]:
    """``--empty``: the package and its chain, no example table, route or event.
    ``migrations/versions/`` is empty until ``sandloom migrate new``."""
    files = _chain_files(name, with_settings=with_settings)
    files["migrations/versions/.gitkeep"] = ""
    return files


def _module_files(
    name: str,
    *,
    with_settings: bool,
    tenant_scoped: bool = True,
    entity: str = "item",
) -> dict[str, str]:
    """The files of a new module. ``tenant_scoped`` (the default): the example
    table is ``TenantScoped``, its event carries the tenant and its tests prove
    the isolation; ``--no-tenant`` leaves all of that out. ``entity`` names the
    example (``item``: ``<Module>Item``, ``<module>_items``, ``/items``,
    ``<module>.item.created.v1``)."""
    cls = camel(name)
    ent = entity
    ents = _plural(ent)
    ent_cls = camel(ent)
    model = f"{cls}{ent_cls}"
    created_event = f"{ent_cls}Created"
    schema_in, schema_out = f"{ent_cls}In", f"{ent_cls}Out"
    labels = ents.replace("_", " ")
    label = ent.replace("_", " ")
    article = "an" if ent[0] in "aeiou" else "a"
    files = _chain_files(name, with_settings=with_settings)
    scoped_import = "TenantScoped, " if tenant_scoped else ""
    item_bases = "TenantScoped, Base" if tenant_scoped else "Base"
    item_doc = (
        "``TenantScoped``: rows belong to the bound tenant and are filtered by it."
        if tenant_scoped
        else "A plain table (``--no-tenant``): for an app without tenants."
    )
    event_tenant = "    tenant_id: UUID\n" if tenant_scoped else ""
    publish_tenant = ", tenant_id=row.tenant_id" if tenant_scoped else ""
    list_doc = (
        f"The newest {labels} first: ``created_at`` (the database clock), then the\n"
        "    UUIDv7 ``id`` (creation order) for rows stamped in the same microsecond."
        + (
            "\n    ``TenantScoped`` keeps them to the bound tenant."
            if tenant_scoped
            else ""
        )
    )
    router_doc = " and binds the tenant" if tenant_scoped else ""
    owner_of = f"the tenant's {labels}" if tenant_scoped else f"the {labels}"
    # The tests take the tenant the app's mode expects at run time (the
    # scaffold never reads TENANCY_MODE): a fresh one under ``multi``, the
    # canonical SINGLE_TENANT_ID under ``single``, where any other tenant is a
    # 403 ``tenant_mismatch``.
    test_user = (
        "as_user(tenant_id=_app_tenant(sandloom_core))"
        if tenant_scoped
        else "as_user(tenant=False)"
    )
    fixtures = "client: Any, sandloom_core: Any" if tenant_scoped else "client: Any"
    uuid_import = "from uuid import UUID, uuid4\n" if tenant_scoped else ""
    tenant_helper = (
        '''

def _app_tenant(core: Any) -> UUID:
    """The tenant this app's mode expects: SINGLE_TENANT_ID when
    TENANCY_MODE=single, else a fresh tenant."""
    settings = core.settings
    if settings.tenancy_mode == "single":
        return UUID(str(settings.single_tenant_id))
    return uuid4()
'''
        if tenant_scoped
        else ""
    )
    settings_import = ""
    settings_reader = ""
    limit_parameter = "limit: Annotated[int, Query(ge=1, le=100)] = 20"
    resolve_limit = ""
    if with_settings:
        settings_import = f"from .settings import {cls}Settings\n"
        settings_reader = (
            "from sandloom.sdk.module import settings_of"
            "  # sandloom: advanced module settings\n"
        )
        limit_parameter = "limit: Annotated[int | None, Query(ge=1, le=100)] = None"
        resolve_limit = (
            "    if limit is None:\n"
            f"        limit = settings_of({cls}Settings).default_page_size\n"
        )
    model_class = _call(f"class {model}", item_bases, ":")
    files[f"models/{ent}.py"] = f'''"""An example table: replace it with your domain."""

import uuid

from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from sandloom.sdk import Base, CreatedAt, {scoped_import}new_id


{model_class}
    """{item_doc}"""

    __tablename__ = "{name}_{ents}"

    # new_id: a time-ordered UUIDv7; CreatedAt: clock_timestamp(), not now()
    # (the transaction's start), so rows of one transaction never tie.
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    title: Mapped[str] = mapped_column(String(255))
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    created_at: Mapped[CreatedAt]
'''
    files["schemas.py"] = f'''"""Request and response shapes (pydantic only)."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class {schema_in}(BaseModel):
    title: str = Field(min_length=1, max_length=255)


class {schema_out}(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    owner_id: UUID
'''
    channel = f"{name}.{ent}.created.v1"
    event_class = _call(f"class {created_event}", f'Event, channel="{channel}"', ":")
    files["events.py"] = f'''"""Events of the {name} module (its own channels)."""

from uuid import UUID

from sandloom.sdk import Event


{event_class}
    {ent}_id: UUID
{event_tenant}'''
    create_def = _call(
        f"async def create_{ent}",
        f"body: {schema_in}, *, owner_id: UUID",
        f" -> {schema_out}:",
    )
    get_def = _call(
        f"async def get_{ent}", f"{ent}_id: UUID", f" -> {schema_out} | None:"
    )
    list_def = _call(
        f"async def list_{ents}", "*, limit: int", f" -> list[{schema_out}]:"
    )
    new_row = _call(f"    row = {model}", "title=body.title, owner_id=owner_id")
    publish = _call(
        f"    await {created_event}", f"{ent}_id=row.id{publish_tenant}", ".publish()"
    )
    fetch_row = _call("    row = await db().get", f"{model}, {ent}_id")
    query = _select_query(model)
    import_events = _import_line(".events", created_event)
    import_model = _import_line(f".models.{ent}", model)
    import_schemas = _import_line(".schemas", f"{schema_in}, {schema_out}")
    files[
        "services.py"
    ] = f'''"""The {name} use cases. ``db()`` is the session of the running unit."""

from uuid import UUID

import sqlalchemy as sa

from sandloom.sdk import db

{import_events}
{import_model}
{import_schemas}


{create_def}
{new_row}
    db().add(row)
    await db().flush()
{publish}
    return {schema_out}.model_validate(row)


{get_def}
{fetch_row}
    return None if row is None else {schema_out}.model_validate(row)


{list_def}
    """{list_doc}"""
    newest = {model}.created_at.desc()
    tie = {model}.id.desc()
{query}
    rows = await db().scalars(query)
    return [{schema_out}.model_validate(row) for row in rows]
'''
    api_create = _call(
        f"async def create_{ent}",
        f"body: {schema_in}, user: CurrentUser",
        f" -> {schema_out}:",
    )
    api_get = _call(
        f"async def get_{ent}",
        f"{ent}_id: UUID, user: CurrentUser",
        f" -> {schema_out}:",
    )
    api_created = _call(
        "    return await services.create_" + ent, "body, owner_id=user.user_id"
    )
    api_found = _call(f"    found = await services.get_{ent}", f"{ent}_id")
    files["api.py"] = f'''"""Routes of the {name} module: ``/api/v1/{name}/...``.

``module_router()`` authenticates every route{router_doc}.
"""

from typing import Annotated
from uuid import UUID

from fastapi import HTTPException, Query

from sandloom.sdk import CurrentUser, module_router
{settings_reader}
from . import services
{import_schemas}
{settings_import}
router = module_router()


@router.post("/{ents}", status_code=201)
{api_create}
{api_created}


@router.get("/{ents}")
async def list_{ents}(
    user: CurrentUser, {limit_parameter}
) -> list[{schema_out}]:
    """A page of {owner_of}.

    ``le=`` caps what one request may load.
    """
{resolve_limit}    return await services.list_{ents}(limit=limit)


@router.get("/{ents}/{{{ent}_id}}")
{api_get}
{api_found}
    if found is None:
        raise HTTPException(status_code=404, detail="{label} not found")
    return found
'''
    files[f"migrations/versions/0001_{name}_baseline.py"] = _baseline(
        name, ents, tenant_scoped=tenant_scoped
    )
    path = f'"/api/v1/{name}/{ents}"'
    create = _call(
        "    created = await client.post",
        f'{path}, json={{"title": "first"}}, headers=headers',
    )
    fetch = _call(
        "    fetched = await client.get",
        f"f\"/api/v1/{name}/{ents}/{{data['id']}}\", headers=headers",
    )
    anonymous = _call(
        "    response = await client.post", f'{path}, json={{"title": "x"}}'
    )
    add_one = _call(
        "        created = await client.post",
        f'{path}, json={{"title": title}}, headers=headers',
    )
    listed = _call("    listed = await client.get", f"{path}, headers=headers")
    page = _call(
        "    page = await client.get",
        f'{path}, params={{"limit": 2}}, headers=headers',
    )
    foreign = _call("    foreign = await client.get", f"{path}, headers=other")
    list_test = f"test_list_{ents}_is_capped"
    other_user = ""
    foreign_check = ""
    if tenant_scoped:
        list_test += "_and_tenant_scoped"
        other_user = "    _, other = as_user(tenant_id=uuid4())\n"
        foreign_check = (
            f"{foreign}\n"
            '    if sandloom_core.settings.tenancy_mode == "single":\n'
            "        # One canonical tenant: a token naming another one is refused.\n"
            "        assert foreign.status_code == 403\n"
            '        assert foreign.json()["code"] == "tenant_mismatch"\n'
            "    else:\n"
            "        assert foreign.json() == []\n"
        )
    over_cap = _call(
        "    over_cap = await client.get",
        f'{path}, params={{"limit": 101}}, headers=headers',
    )
    create_test = _call(
        f"async def test_create_and_read_{article}_{ent}", fixtures, " -> None:"
    )
    list_def_test = _call(f"async def {list_test}", fixtures, " -> None:")
    auth_test = _call(
        f"async def test_{ents}_need_an_authenticated_user",
        "client: Any",
        " -> None:",
    )
    files[
        f"tests/test_{name}.py"
    ] = f'''"""Tests of the {name} module (sandloom.sdk.testing fixtures)."""

from typing import Any
{uuid_import}
import pytest

from sandloom.sdk.testing import as_user, published

from ..events import {created_event}

pytestmark = pytest.mark.integration
{tenant_helper}

{create_test}
    _, headers = {test_user}
{create}
    assert created.status_code == 201, created.text
    assert len(published({created_event})) == 1
    data = created.json()
{fetch}
    assert fetched.status_code == 200
    assert fetched.json()["title"] == "first"


{list_def_test}
    _, headers = {test_user}
{other_user}    for title in ("a", "b", "c"):
{add_one}
        assert created.status_code == 201, created.text
{listed}
    assert listed.status_code == 200
    # Newest first, deterministically: all three rows share one transaction.
    assert [item["title"] for item in listed.json()] == ["c", "b", "a"]
{page}
    assert len(page.json()) == 2
{foreign_check}{over_cap}
    assert over_cap.status_code == 422


{auth_test}
{anonymous}
    assert response.status_code == 401
'''
    return files


_MAKO = '''"""${message}

Revision ID: ${up_revision}
Revises: ${down_revision | comma,n}
Create Date: ${create_date}

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
${imports if imports else ""}

# revision identifiers, used by Alembic.
revision: str = ${repr(up_revision)}
down_revision: str | Sequence[str] | None = ${repr(down_revision)}
branch_labels: str | Sequence[str] | None = ${repr(branch_labels)}
depends_on: str | Sequence[str] | None = ${repr(depends_on)}


def upgrade() -> None:
    ${upgrades if upgrades else "pass"}


def downgrade() -> None:
    ${downgrades if downgrades else "pass"}
'''


def _baseline(name: str, plural: str = "items", *, tenant_scoped: bool = True) -> str:
    table = f"{name}_{plural}"
    rls_import = f"{RLS_IMPORT}\n\n" if tenant_scoped else ""
    tenant_column = (
        '        sa.Column("tenant_id", sa.Uuid(), nullable=False),\n'
        if tenant_scoped
        else ""
    )
    tenant_index = (
        f'    op.create_index(op.f("ix_{table}_tenant_id"), "{table}", ["tenant_id"])\n'
        if tenant_scoped
        else ""
    )
    drop_tenant_index = (
        f'    op.drop_index(op.f("ix_{table}_tenant_id"), table_name="{table}")\n'
        if tenant_scoped
        else ""
    )
    up_tail = down_head = ""
    if tenant_scoped:
        up_tail, down_head = _rls_block(table)
    return f'''"""{name} baseline: the example table (rendered by `sandloom add module`)

Revision ID: 0001_{name}
Revises:
Create Date: generated

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

{rls_import}revision: str = "0001_{name}"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "{table}",
{tenant_column}        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
{tenant_index}    op.create_index(op.f("ix_{table}_owner_id"), "{table}", ["owner_id"])
{up_tail}

def downgrade() -> None:
{down_head}    op.drop_index(op.f("ix_{table}_owner_id"), table_name="{table}")
{drop_tenant_index}    op.drop_table("{table}")
'''


def add_module(
    name: str,
    where: Layout,
    *,
    with_settings: bool = False,
    entity: str | None = None,
    empty: bool = False,
) -> list[Path]:
    """``sandloom add module <name>``: a new package; refuses an existing one.

    The package carries one example entity, ``item`` unless ``entity`` names
    another, or none with ``empty`` (the package and its migration chain only).
    ``settings.py`` is written on ``with_settings`` only.

    Also wires it where its project loads modules (``wire_module``: the
    framework tree's ``LOCAL_MODULES``, an ``SANDLOOM_MODULES`` list in the env
    files and the monolith profile; an ``sandloom new`` app discovers its modules
    and lists nothing). In the framework tree, whose suite does not activate
    the ``sandloom.sdk.testing`` plugin, the module gets a one-line
    ``tests/conftest.py`` with the kit's fixtures. Returns created and edited
    files.
    """
    _check_name(name, "the module name")
    if entity is not None:
        _check_name(entity, "the entity name")
        # The example names the entity's id ``<entity>_id`` (route parameter,
        # service argument, event field) next to the columns every module's
        # example carries: a name that makes it one of them would write the
        # field twice (a SyntaxError in services.py).
        framework = {"owner_id"} | ({"tenant_id"} if where.tenant_scoped else set())
        if f"{entity}_id" in framework:
            raise GeneratorError(
                f"the entity name {entity!r} makes the example's {entity}_id the "
                f"{entity}_id the scaffold already writes for the row's "
                f"{entity}: give the entity another name"
            )
        if empty:
            raise GeneratorError(
                "--entity names the example entity and --empty leaves it out: "
                "give one of them"
            )
    if empty and not where.tenant_scoped:
        raise GeneratorError(
            "--empty has no table, so --no-tenant has nothing to change: "
            "give one of them"
        )
    target = where.module_dir(name)
    if target.exists():
        raise GeneratorError(f"{target} already exists")
    if empty:
        files = _empty_files(name, with_settings=with_settings)
    else:
        files = _module_files(
            name,
            with_settings=with_settings,
            tenant_scoped=where.tenant_scoped,
            entity=entity or "item",
        )
    if where.framework_tree:
        files["tests/conftest.py"] = FRAMEWORK_TREE_CONFTEST
    if not contract_inherited(target.parent):
        # Agents working in the module get its rules (Claude Code reads the
        # nested CLAUDE.md, which imports AGENTS.md; Codex reads AGENTS.md).
        files["AGENTS.md"] = module_contract()
        files["CLAUDE.md"] = "@AGENTS.md\n"
    created = [_write(target / rel, body) for rel, body in files.items()]
    return created + wire_module(where.dotted(name), target)
