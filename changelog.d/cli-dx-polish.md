### Fixed

- **Generated contract DTOs match `ruff format` on short `Literal` defaults** (cli-dx-polish). `dto_copies.fit_lines()` now parenthesises a short bracket-free RHS default after ` = ` before splitting brackets on the LHS, matching `ruff format` at 88 columns.
- **`sandloom add contract` and `sandloom add saga` validate both files before writing and merge imports via AST** (cli-dx-polish). A missing `command` import is merged into an existing `from sandloom.sdk import ...` statement instead of failing on a rigid substring check, and syntax/import errors never leave orphaned DTO classes in `schemas.py`.
- **Scaffolded module DB tests carry `pytestmark = pytest.mark.integration`** (cli-dx-polish). `sandloom add module` now marks both `tests/test_<module>.py` and `tests/test_migrations.py` so `sandloom test --fast` passes out of the box on PostgreSQL applications.
