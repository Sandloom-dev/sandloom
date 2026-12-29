### Fixed

- **The pytest plugin registers the `integration` marker** (plugin-marker-and-add-task-import). Applications created before `0.7.0b1` no longer see `PytestUnknownMarkWarning: Unknown pytest.mark.integration` on scaffolded module tests.
- **`sandloom add task` and `sandloom add contract-use` wrap long merged `sandloom.sdk.module` imports at 88 columns** (plugin-marker-and-add-task-import). `_import_requirement` now handles both single-line and multi-line imports, preserving trailing `#` comments and matching `ruff format` / `isort`.
