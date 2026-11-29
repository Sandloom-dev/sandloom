"""The declarative ``Base`` every kernel and module model shares.

Re-exported by the public :mod:`sandloom.core.orm` (models import it from there);
defined at the bottom of the relational layer so the kernel's own tables
(:mod:`sandloom.core.sql_alchemy.models`) do not import the public ORM surface.
"""

from typing import Any

from sqlalchemy import event, inspect
from sqlalchemy.orm import DeclarativeBase, Mapper, RelationshipProperty


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy models.

    ``eager_defaults``: a flush reads back every value the database set
    (``CreatedAt`` on insert, ``UpdatedAt`` on update) with ``RETURNING``, so a
    model's ``created_at`` / ``updated_at`` are loaded right after
    ``flush()``: no ``await db().refresh(row)``. It holds for every model,
    also one that declares its own ``__mapper_args__`` (polymorphic
    inheritance); a model that names ``eager_defaults=False`` there keeps
    that choice.

    ``raise_on_sql``: relationships default to ``lazy="raise_on_sql"`` rather
    than SQLAlchemy's ``"select"``, so an unloaded relationship raises
    ``InvalidRequestError`` before an async session can emit hidden SQL and
    fail with ``MissingGreenlet`` (or trigger an N+1 loop). Load relationships
    explicitly per query with ``selectinload(...)`` / ``joinedload(...)``, or
    declare an explicit strategy such as ``lazy="selectin"`` / ``lazy="joined"``
    / ``lazy="write_only"`` / ``lazy="raise"`` on the ``relationship()``.
    """


def base_mappers(base: type[DeclarativeBase] = Base) -> frozenset[Mapper[Any]]:
    """The mapper of every model declared on ``base`` (``Base``).

    Read the models through this, never through ``Base.registry.mappers``
    (enforced by ``tests/architecture/test_base_mappers_ratchet.py``): that
    raises ``UnmappedClassError`` for as long as the registry holds a class
    whose declaration failed. A model refused when it is declared (the
    stale-write check of ``Versioned``, a table without a primary key) stays
    registered, half built, until the garbage collector frees it, and every
    reader of the registry (module load, the manifest, the migration checks)
    would fail on a class that no module owns. A class that never got a mapper
    has no table and nothing to report, so it is left out; ``inspect(...,
    raiseerr=False)`` is ``None`` for it.
    """
    found: set[Mapper[Any]] = set()
    seen: set[type] = set()
    pending: list[type] = list(base.__subclasses__())
    while pending:
        cls = pending.pop()
        if cls in seen:
            continue
        seen.add(cls)
        pending.extend(cls.__subclasses__())
        mapper: Mapper[Any] | None = inspect(cls, raiseerr=False)
        if mapper is not None:
            found.add(mapper)
    return frozenset(found)


@event.listens_for(Base, "instrument_class", propagate=True)
def _eager_defaults(mapper: Mapper[Any], class_: type) -> None:
    """Turn SQLAlchemy's unset ``eager_defaults`` (``"auto"``: read back the
    insert only) into ``True`` for every mapped model. A listener, not a
    ``__mapper_args__`` on ``Base``: a model's own ``__mapper_args__`` replaces
    one inherited from ``Base`` and would lose the setting."""
    if mapper.eager_defaults == "auto":
        mapper.eager_defaults = True


@event.listens_for(Base, "before_mapper_configured", propagate=True)
def _raise_on_sql_relationships(mapper: Mapper[Any], class_: type) -> None:
    """Default ``relationship()`` loading on ``Base`` models to
    ``"raise_on_sql"`` so implicit lazy loads raise ``InvalidRequestError``
    instead of hitting ``MissingGreenlet`` under async sessions or causing
    N+1 queries. Explicit strategies (``selectin``, ``joined``, ``subquery``,
    ``write_only``, ``raise``, ``dynamic``, ...) are preserved.
    """
    for prop in mapper.iterate_properties:
        if not isinstance(prop, RelationshipProperty):
            continue
        if prop.lazy in ("select", True):
            prop.lazy = "raise_on_sql"
            prop.strategy_key = (("lazy", "raise_on_sql"),)
        if prop.backref is not None:
            if isinstance(prop.backref, str):
                prop.backref = (prop.backref, {"lazy": "raise_on_sql"})
            else:
                backref_key, backref_kw = prop.backref
                if backref_kw.get("lazy", "select") in ("select", True):
                    prop.backref = (
                        backref_key,
                        {**backref_kw, "lazy": "raise_on_sql"},
                    )


__all__ = ["Base", "base_mappers"]
