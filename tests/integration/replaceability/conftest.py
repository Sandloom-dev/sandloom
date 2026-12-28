"""The replaceability fixtures' shared ``infra`` fixture.

Defined in ``test_replaceability.py``; offered here so ``test_trust_rows.py``
uses it without importing a fixture by name (each test module still gets its
own database: the fixture is module-scoped).
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from typing import Any

import pytest
from test_replaceability import infra  # noqa: F401 - the module-scoped fixture


def _is_pocapp_module(mod: str) -> bool:
    return mod == "pocapp" or mod.startswith("pocapp.")


@pytest.fixture(scope="module", autouse=True)
def _leave_no_pocapp_models_registered() -> Iterator[None]:
    """``split_env`` calls ``boot.load_topology`` in-process, which imports
    ``pocapp.modules.notes`` and registers table ``notes_items`` on the shared
    SQLAlchemy ``Base.metadata``. Dispose ``pocapp.*`` mappers, tables, class
    registry entries, and ``sys.modules`` at module teardown so later tests
    generating a ``probe`` app with ``notes`` in the same worker do not collide."""
    from sandloom.core.sql_alchemy.base import Base, base_mappers

    saved_tables = set(Base.metadata.tables)
    saved_registry = set(Base.registry._class_registry)
    saved_mappers = base_mappers(Base)
    try:
        yield
    finally:
        disposed_tables: set[str] = set()
        disposed_classes: set[type[Any]] = set()
        for mapper in base_mappers(Base):
            if mapper in saved_mappers:
                continue
            cls = mapper.class_
            if not _is_pocapp_module(getattr(cls, "__module__", "")):
                continue
            disposed_classes.add(cls)
            for table in mapper.tables:
                disposed_tables.add(table.key)
            manager = mapper.class_manager
            Base.registry._dispose_manager_and_mapper(manager)
            Base.registry._managers.pop(manager, None)
        for name in list(Base.metadata.tables):
            if name not in saved_tables and name in disposed_tables:
                Base.metadata.remove(Base.metadata.tables[name])
        for key in list(Base.registry._class_registry):
            if key in saved_registry:
                continue
            entry = Base.registry._class_registry.get(key)
            if entry in disposed_classes or _is_pocapp_module(
                getattr(entry, "__module__", "")
            ):
                Base.registry._class_registry.pop(key, None)
        for mod_name in [m for m in sys.modules if _is_pocapp_module(m)]:
            del sys.modules[mod_name]
