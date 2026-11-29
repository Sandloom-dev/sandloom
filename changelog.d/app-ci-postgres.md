### Changed

- Verified and locked in that generated apps' CI (`.github/workflows/ci.yml` + committed `.env.test`) runs `sandloom test --ci --full` against PostgreSQL (`postgres:16`) by default for both lean and batteries-included apps, with matching service credentials/port and no SQLite override. Documented the default PostgreSQL CI behavior in `docs/infrastructure/database.md`.
