### Added

- `sandloom generate` now writes typed `role="view"` event classes for every producer channel into `<app>/shared/events/<channel_stem>.py` (applications) and `<module>/_generated/events/<channel_stem>.py` (module distributions declaring `define_module(..., consumes_events=[...])`). Imported generated views never register a producer, cannot publish, carry provenance headers, and are verified by `sandloom generate --check` / `sandloom test` (ADR-0013 amendment).
- Documented generated event views and the zero-framework abstract `Event` base alternative in `docs/modules/between/events.md`.

### Changed

- Upgrade: run `uv run sandloom generate` in existing applications to generate `<app>/shared/events/<channel_stem>.py` (and `events/__init__.py`) so `sandloom generate --check` / `sandloom test` stay green. Existing hand-written event views continue to work unchanged.
