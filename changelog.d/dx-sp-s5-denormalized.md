### Added

- `sandloom.sdk.events.decode(view, envelope)` to decode a delivered `EventEnvelope` payload into an `Event` view (ignoring unknown keys at every depth).
- Declarative denormalised projections via `Denormalized` and `Projection(..., denormalize=...)` in `sandloom.sdk.projections`: serialises writers on a local, version-guarded snapshot table (lock order: snapshot -> rows), inserts a `NULL`-version placeholder with no RPC when a primary event arrives first, refuses `delta` and `tombstone` mappers, requires tenant-first snapshot keys and nullable version columns (`SANDLOOM-B012`), and rebuilds denormalised sources before primary rows.
- `Projection(..., consumer_names=...)` to preserve existing durable consumer names when migrating hand-written L2 projection consumers to declarative `Projection`.

### Changed

- Rewrote `examples/projecthub` taskboard on declarative `Projection(denormalize=...)` and S4 generated event views.

### Upgrade note

Apps that copied the earlier hand-written `taskboard` locked-snapshot pattern (`consumers.py` + `rebuilder.py` with `ProjectSnapshot`) can migrate to `Projection(..., denormalize=[Denormalized(...)], consumer_names={...})`:

1. Add a migration making the snapshot's version column and the projection's denormalised version column nullable, and ensuring unique constraints exist on `("tenant_id", <aggregate_id>)` for both tables.
2. Move the declaration to `<module>/projections.py` using `Denormalized(...)` and pass `consumer_names=` with your existing durable consumer names so the consumer inbox keeps its identity.
3. Remove the hand-written `consumers.py`, `rebuilder.py`, and `_setup` projection registration; `define_module` discovers the projection automatically.
