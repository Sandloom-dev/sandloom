### Changed

- `Base` (`sandloom.core.sql_alchemy.base.Base`) now defaults every `relationship()` (and `backref`) that leaves `lazy` unset (or sets `lazy="select"`) to `lazy="raise_on_sql"`. Accessing an unloaded relationship now raises `sqlalchemy.exc.InvalidRequestError` immediately instead of hitting `MissingGreenlet` under async sessions or triggering N+1 queries. Explicit `lazy=` strategies (`selectin`, `joined`, `write_only`, `raise`, etc.) are preserved, and eager loading with `selectinload()` / `joinedload()` is documented in `docs/modules/database/conventions.md`.
