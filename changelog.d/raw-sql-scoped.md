### Added

- **`scoped_text()` for tenant-scoped raw SQL** (raw-sql-scoped). Added `scoped_text(sql, *, param="tenant_id", **params)` to `sandloom.sdk.tenant` and `sandloom.core.tenant`. It fails closed without a bound tenant, requires `:<param>` in the SQL text, binds the current tenant parameter as `Uuid`, rejects overriding that parameter at call or execute time, and is verified at the cursor guard so reporting queries (CTEs, window functions) run without `unscoped()`.

### Changed

- **Refined `SANDLOOM-C015` (`unsafe-tenant-sql`) for global-table raw SQL** (raw-sql-scoped). Static `text()`, `DDL()`, and `literal_column()` calls (and single-assignment module string constants) that name no `TenantScoped` table now pass `sandloom check` without `unscoped()`. Raw SQL naming a `TenantScoped` table, dynamic SQL, unreadable `U&"..."` identifiers, `exec_driver_sql`, and `Model.__table__` still fail `C015` and direct callers to `scoped_text()` or `unscoped()`.
