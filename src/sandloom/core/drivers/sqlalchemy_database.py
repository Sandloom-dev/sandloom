"""Built-in SQLAlchemy database driver.

Produces a :class:`~sandloom.core.infra.contracts.DatabaseProvider` backed by an
async SQLAlchemy engine. Supports any number of named instances, each with its
own engine/pool — this is what makes "different databases simultaneously"
work: ``database/default`` and ``database/analytics`` are independent engines
selected purely by configuration.

This driver is the SOLE constructor of SQLAlchemy engines, including the
process-wide ``default`` one (:func:`get_default_engine` /
:func:`get_default_sessionmaker`, built lazily so importing never opens a pool).
The raw request dependency ``sandloom.core._internal.db_provider.get_db`` wraps the
sessionmaker built here. The ``default`` instance
reuses that single engine/pool whenever its URL matches ``DATABASE_URL``; any
other instance (or a default whose URL was overridden via ``INFRA``) gets a
freshly built engine.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
from collections.abc import Callable, Mapping
from typing import Any, Self, TypeVar

from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy import MetaData, event, exc, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool, StaticPool

import sandloom.core.observability.metrics as _metrics
import sandloom.core.runtime as _runtime
import sandloom.core.sql_alchemy.driver_compat as _driver_compat
import sandloom.core.sql_alchemy.model_schema as _model_schema
import sandloom.core.sql_alchemy.planner_adapter as _planner_adapter
import sandloom.core.sql_alchemy.portable as _portable
from sandloom.core.config.settings import settings
from sandloom.core.contracts.uow import UnitOfWorkContract
from sandloom.core.descriptors import HealthResult
from sandloom.core.drivers.dbapi_aiosqlite import (
    AIOSQLITE,
    MEMORY_WITHHELD_FEATURES,
    SqliteUnavailable,
    in_memory,
    is_sqlite_url,
    set_aside_database_file,
    sqlite_url_problem,
)
from sandloom.core.drivers.dbapi_asyncpg import ASYNCPG
from sandloom.core.drivers.linger_pool import LingeringQueuePool
from sandloom.core.infra.capabilities import DATABASE_RENDERER_FEATURES
from sandloom.core.infra.config import DEFAULT_INSTANCE, InstanceConfig
from sandloom.core.infra.contracts import (
    AuditStore,
    CommandLogStore,
    DatabaseProvider,
    OutboxStore,
    RequestLogStore,
    UnitSession,
)
from sandloom.core.infra.ports._base import health_failure_details
from sandloom.core.sql_alchemy.base import Base
from sandloom.core.sql_alchemy.command_log import sql_alchemy_command_log_store
from sandloom.core.sql_alchemy.dbapi import (
    CONNECTION_RECOVERY,
    DbapiAdapter,
    dbapi_adapter,
    dbapi_adapter_of,
    dbapi_of_url,
    register_shipped_dbapi_adapter,
)
from sandloom.core.sql_alchemy.dead_connection import install_dead_connection_handling
from sandloom.core.sql_alchemy.outbox_store import (
    sql_alchemy_audit_store,
    sql_alchemy_outbox_store,
)
from sandloom.core.sql_alchemy.portable import (
    check_server_version,
    dialect_name,
    dialect_of_url,
    renderer_features,
    schema_from_models,
    serial_writers,
    transaction_options_for,
)
from sandloom.core.sql_alchemy.reconnect import install_reconnect_backoff
from sandloom.core.sql_alchemy.request_log import sql_alchemy_request_log_store
from sandloom.core.sql_alchemy.tenant_rls import (
    RowSecurityUnavailable,
    TenantRLSConfigError,
    install_tenant_rls,
    row_security_problem,
    tenant_rls_coverage,
    verify_tenant_rls_roles,
)
from sandloom.core.sql_alchemy.uow import SQLAlchemyUnitOfWork
from sandloom.core.sql_alchemy.write_admission import (
    KernelSession,
    install_write_admission,
)

_logger = logging.getLogger("sandloom.tenant_rls")

#: Features every SQLAlchemy database instance provides unconditionally.
SQLALCHEMY_DB_BASE_FEATURES = frozenset(
    {
        "transactions",
        "savepoints",
        "transactional_outbox",
        "audit",
        "command_idempotency",
        "http_idempotency",
        "write_admission",
    }
)

#: Per-instance opt-in features: advertised by a provider only when the
#: instance's option of the same name is on.
SQLALCHEMY_DB_OPTIONAL_FEATURES = frozenset({"tenant_rls"})

#: The SQL dialects this driver serves: PostgreSQL, and SQLite (through
#: aiosqlite, for development and tests); see docs/infrastructure/database.md.
SQLALCHEMY_SQL_DIALECTS = frozenset({"postgresql", "sqlite"})

#: Driver-level declaration (what the driver CAN provide) used for the
#: build-free registry registration. A built provider's ``features()`` is the
#: instance-accurate subset — see :func:`sqlalchemy_db_features`.
SQLALCHEMY_DB_FEATURES = (
    SQLALCHEMY_DB_BASE_FEATURES
    | SQLALCHEMY_DB_OPTIONAL_FEATURES
    | DATABASE_RENDERER_FEATURES
)


class SQLAlchemyDatabaseOptions(BaseModel):
    """Config-shape schema for the ``sqlalchemy`` database driver.

    Validates an instance's ``options`` (``INFRA["database"][<name>]``) so a
    misshapen / typo'd key fails fast at startup instead of silently falling
    back to ``DATABASE_URL``. ``url`` is optional (the driver falls back to the
    flat ``DATABASE_URL`` when omitted); ``extra="forbid"`` turns an unknown key
    (e.g. ``ur1`` for ``url``) into a :class:`ConfigSchemaError`.
    """

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    url: str | None = None
    #: Opt-in PostgreSQL Row-Level Security defense in depth: keep the
    #: transaction-local ``sandloom.tenant_id`` setting in sync with the tenant
    #: context (see ``sandloom.core.sql_alchemy.tenant_rls``).
    tenant_rls: bool = False
    #: DSN of the SYSTEM channel (a separate least-privilege login role, e.g.
    #: ``sandloom_system``) used only by framework-internal cross-tenant work
    #: (``sandloom.core.drivers.system_db``). The ``default`` instance falls
    #: back to ``DATABASE_SYSTEM_URL``. Requires ``tenant_rls``.
    system_url: str | None = None
    #: Fail startup when no system channel is configured (deployments whose
    #: operations rely on cross-tenant system jobs).
    require_system_channel: bool = False

    @model_validator(mode="before")
    @classmethod
    def _removed_options(cls, value: Any) -> Any:
        # ``verify_roles`` (the 0.7 escape hatch that skipped the RLS role
        # check) was removed in 0.8: the check always runs on tenant_rls.
        if isinstance(value, Mapping) and "verify_roles" in value:
            raise ValueError(
                "the instance option verify_roles was removed in 0.8: the "
                "startup check that the application role cannot escape "
                "Row-Level Security always runs on a tenant_rls instance — "
                "drop the option and fix the role"
            )
        return value


def sqlalchemy_db_features(options: Mapping[str, object]) -> frozenset[str]:
    """The features an instance configured with ``options`` advertises.

    The base features, plus what the SQL dialect renderer of the instance's
    URL declares (``skip_locked``, ``transaction_locks``, …), plus
    ``tenant_rls`` when that option is on. Build-free: options and the URL's
    dialect only, never the server, so the registry's preflight stays exact.
    """
    url = str(options.get("url") or settings.database_url)
    features = SQLALCHEMY_DB_BASE_FEATURES | renderer_features(dialect_of_url(url))
    if is_sqlite_url(url) and in_memory(url):
        # One connection and no WAL: no snapshot a writer could change, no
        # second writer to exclude (only a test engine is ever in memory).
        features -= MEMORY_WITHHELD_FEATURES
    tenant_rls = SQLAlchemyDatabaseOptions.model_validate(
        {"tenant_rls": options.get("tenant_rls", False)}
    ).tenant_rls
    if tenant_rls:
        features |= {"tenant_rls"}
    return features


#: ``features_for`` answers, keyed on the options it reads (the URL and the
#: ``tenant_rls`` option), each with the URL's SQL dialect renderer it was
#: computed with: a request's feature check reads it without parsing the URL,
#: and a renderer registered or replaced since (another object) recomputes it.
_FEATURES_MEMO: dict[tuple[str, object], tuple[object, frozenset[str]]] = {}
#: URL -> its SQLAlchemy dialect name (``make_url`` once per URL).
_DIALECT_OF_URL: dict[str, str] = {}
#: Entries kept before a memo starts over (tests build many sqlite URLs).
_MEMO_LIMIT = 256


def _memo_put(memo: dict[Any, Any], key: Any, value: Any) -> None:
    if len(memo) >= _MEMO_LIMIT:
        memo.clear()
    memo[key] = value


def _pool_snapshot(pool: Any) -> dict[str, int] | None:
    """Occupancy of a QueuePool-like pool, or ``None`` without accounting."""
    try:
        size = int(pool.size())
        checked_out = int(pool.checkedout())
        idle = int(pool.checkedin())
        overflow = max(0, int(pool.overflow()))
        max_overflow = max(0, int(getattr(pool, "_max_overflow", 0)))
    except (AttributeError, TypeError, ValueError):
        return None
    # Checkouts queued for a fair handoff behind an exhausted pool.
    waiters = pool.checkout_waiters() if isinstance(pool, LingeringQueuePool) else 0
    return {
        "size": size,
        "max": size + max_overflow,
        "checked_out": max(0, checked_out),
        "idle": max(0, idle),
        "overflow": overflow,
        "waiters": max(0, waiters),
    }


def _isolation_material(url: Any, instance: int) -> str:
    """What names the store ``url`` points at (no credentials); ``instance``
    tells apart in-memory databases, which share nothing."""
    backend = url.get_backend_name()
    database = url.database
    if backend == "sqlite":
        if not database or database == ":memory:" or "mode=memory" in str(database):
            database = f":memory:{os.getpid()}:{instance}"
        else:
            database = os.path.abspath(database)
    hosts = url.query.get("host", ())
    if isinstance(hosts, str):
        hosts = (hosts,)
    return "|".join(
        (backend, str(url.host), str(url.port), str(database), *sorted(hosts))
    )


_D = TypeVar("_D", bound="SQLAlchemyDatabaseProvider")


class SQLAlchemyDatabaseProvider(DatabaseProvider):
    """A single SQLAlchemy-backed database instance."""

    contract_version = 2
    supported_features = SQLALCHEMY_DB_FEATURES
    options_schema = SQLAlchemyDatabaseOptions

    @classmethod
    def from_config(cls, config: InstanceConfig) -> Self:
        return _build_sqlalchemy_database(cls, config)

    @classmethod
    def features_for(cls, options: Mapping[str, Any]) -> frozenset[str]:
        """The base features, the URL's renderer features and ``tenant_rls``
        when that option is on (:func:`sqlalchemy_db_features`). Memoised per
        URL and ``tenant_rls`` option with the renderer it was computed with,
        so the answer still follows the renderer registered for the URL's
        dialect (another renderer object recomputes it)."""
        url = str(options.get("url") or settings.database_url)
        key = (url, options.get("tenant_rls", False))
        try:
            memo = _FEATURES_MEMO.get(key)
        except TypeError:  # an unhashable option value: computed each time
            return sqlalchemy_db_features(options) & SQLALCHEMY_DB_FEATURES
        dialect = _DIALECT_OF_URL.get(url)
        if dialect is None:
            dialect = dialect_of_url(url)
            _memo_put(_DIALECT_OF_URL, url, dialect)
        renderer = _portable.sql_dialect(dialect)
        if memo is not None and memo[0] is renderer:
            return memo[1]
        found = sqlalchemy_db_features(options) & SQLALCHEMY_DB_FEATURES
        _memo_put(_FEATURES_MEMO, key, (renderer, found))
        return found

    def __init__(
        self,
        *,
        name: str,
        driver: str,
        options: dict[str, object],
        engine: AsyncEngine,
        session_factory: async_sessionmaker[AsyncSession],
        owns_engine: bool,
        contract_engine: Callable[[], AsyncEngine | None] | None = None,
    ) -> None:
        super().__init__(name=name, driver=driver, options=options)
        self._rls_options = _validated_rls_options(name, options)
        self._engine = engine
        self._session_factory = session_factory
        # The shared process-wide engine is disposed by its owner, not here.
        self._owns_engine = owns_engine
        # Dedicated pool for contract calls' own UoWs (built lazily on first
        # use). ``None`` from the factory = no separate pool for this backend.
        self._contract_engine_factory = contract_engine
        self._contract_engine: AsyncEngine | None = None
        self._contract_session_factory: async_sessionmaker[AsyncSession] | None = None
        self._contract_resolved = False
        self._uow_factory: Callable[[], UnitOfWorkContract] | None = None
        self._contract_factory: Callable[[], UnitOfWorkContract] | None = None
        #: the read scope's factory: ``False`` until first asked (cached)
        self._contract_read_factory: Callable[[], UnitOfWorkContract] | bool | None = (
            False
        )
        #: Dedicated single-connection engine for readiness probes (lazy).
        self._probe_engine: AsyncEngine | None = None

    @property
    def engine(self) -> AsyncEngine:
        return self._engine

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        return self._session_factory

    def outbox(self) -> OutboxStore:
        return sql_alchemy_outbox_store()

    def pool_stats(self) -> list[dict[str, Any]]:
        """Point-in-time pool occupancy (``sandloom_db_pool_*`` gauges; read-only).

        ``pool`` = ``main`` / ``contract`` (only once that pool was built).
        Pools without accounting (``NullPool``, SQLite's) are left out.
        """
        stats: list[dict[str, Any]] = []
        for label, engine in (
            ("main", self._engine),
            ("contract", self._contract_engine),
        ):
            if engine is None:
                continue
            row = _pool_snapshot(engine.pool)
            if row is not None:
                stats.append({"pool": label, **row})
        return stats

    def audit(self) -> AuditStore:
        return sql_alchemy_audit_store()

    def command_log(self) -> CommandLogStore:
        return sql_alchemy_command_log_store()

    def has_pending_changes(self, session: UnitSession) -> bool:
        """Unflushed ORM changes in ``session`` (COMMIT would flush them)."""
        sync: Any = getattr(session, "sync_session", session)
        try:
            return not sync._is_clean()
        except AttributeError:  # not an ORM session
            return False

    def request_log(self) -> RequestLogStore:
        return sql_alchemy_request_log_store()

    def planner_adapter(
        self, *, contract: bool = False
    ) -> _planner_adapter.SQLAlchemyExecutionAdapter:
        """The planner adapter of this instance (built once).

        ``contract=True``: the one on the DEDICATED contract pool. Declared
        reads run by a contract call lease from the contract pool, exactly
        like the contract's own Unit of Work would, so a contract called by a
        request that holds a request-pool connection can never starve on that
        pool. Without a separate pool: the regular adapter.
        """
        if contract:
            self.contract_uow_factory()  # resolves the contract engine (lazily)
            engine = self._contract_engine
            if engine is not None:
                adapter = getattr(self, "_contract_execution_adapter", None)
                if adapter is None:
                    adapter = self._contract_execution_adapter = (
                        _planner_adapter.SQLAlchemyExecutionAdapter(engine)
                    )
                return adapter
        adapter = getattr(self, "_execution_adapter", None)
        if adapter is None:
            adapter = self._execution_adapter = (
                _planner_adapter.SQLAlchemyExecutionAdapter(self._engine)
            )
        return adapter

    def uow_factory(self) -> Callable[[], UnitOfWorkContract]:
        # One stable factory per provider: the post-commit coalescer batches
        # mark-delivered UPDATEs per factory, so equal databases must compare
        # equal (a fresh closure per request would defeat the batching).
        factory = self._uow_factory
        if factory is None:
            session_factory = self._session_factory

            def _factory() -> UnitOfWorkContract:
                return SQLAlchemyUnitOfWork(session_factory=session_factory)

            factory = self._uow_factory = _factory
        return factory

    def contract_uow_factory(self) -> Callable[[], UnitOfWorkContract]:
        """UoW factory on the DEDICATED contract pool (same database).

        A local contract call opens its own Unit of Work while the request
        that made it still holds a connection from the request pool; serving it
        from a separate pool (``CONTRACT_DB_POOL_SIZE``) means it can never
        starve on that pool. Connections carry ``lock_timeout``
        (``CONTRACT_DB_LOCK_TIMEOUT_MS``) so a contract waiting on a row lock
        held by its own caller fails fast instead of hanging. Backends without
        a separate pool (SQLite) use the regular factory.
        """
        if not self._contract_resolved:
            self._contract_resolved = True
            engine = (
                self._contract_engine_factory()
                if self._contract_engine_factory is not None
                else None
            )
            if engine is not None:
                self._contract_engine = engine
                self._contract_session_factory = async_sessionmaker(
                    bind=engine,
                    class_=AsyncSession,
                    sync_session_class=KernelSession,
                    expire_on_commit=False,
                )
        session_factory = self._contract_session_factory
        if session_factory is None:
            return self.uow_factory()
        factory = self._contract_factory
        if factory is None:

            def _factory() -> UnitOfWorkContract:
                return SQLAlchemyUnitOfWork(session_factory=session_factory)

            factory = self._contract_factory = _factory
        return factory

    def contract_read_uow_factory(self) -> Callable[[], UnitOfWorkContract] | None:
        """UoW factory of a contract read scope's shared unit (one transaction
        a request's local read contracts share, rolled back after them).

        On a database whose writers are serial (SQLite) it is a read-only
        unit (deferred, refusing writes): a writable one would begin by
        taking the one write lock and hold it while the request goes on, so
        the request's own write units would wait for it. Elsewhere
        ``None``: the scope uses the contract factory, unchanged.
        """
        factory = self._contract_read_factory
        if factory is False:
            if not serial_writers(dialect_name(self._engine)):
                self._contract_read_factory = None
                return None
            engine = self._engine
            maker = async_sessionmaker(
                bind=engine.execution_options(
                    **transaction_options_for(engine, read_only=True, snapshot=None)
                ),
                class_=AsyncSession,
                sync_session_class=KernelSession,
                expire_on_commit=False,
            )

            def _factory() -> UnitOfWorkContract:
                return SQLAlchemyUnitOfWork(session_factory=maker)

            factory = self._contract_read_factory = _factory
        return factory if callable(factory) else None

    async def ensure_model_schema(
        self, metadata: MetaData | None = None, *, recreate: bool
    ) -> bool:
        """Build the schema of ``metadata`` here when this database takes its
        schema from the models (its renderer's ``schema_from_models``:
        SQLite); ``None``: every mapped table. A database whose tables
        differ from the models refuses (SANDLOOM-B028); with ``recreate``
        its file is set aside (``<file>.stale-<UTC time>``, nothing dropped)
        and a fresh one built.
        The engine's pool is released afterwards, so no connection opened on
        this event loop outlives it (a worker forks after). False: this
        database runs the migration chains, nothing was done."""
        if not schema_from_models(dialect_name(self._engine)):
            return False
        url = self._engine.url

        async def set_aside() -> str:
            return set_aside_database_file(url)

        try:
            await _model_schema.ensure_model_schema(
                self._engine,
                Base.metadata if metadata is None else metadata,
                where=f"database/{self.name} ({url.database})",
                set_aside=set_aside if recreate else None,
            )
        finally:
            await self._engine.dispose()
        return True

    async def aopen(self) -> None:
        """Verify the RLS role setup at startup (``tenant_rls`` instances only).

        A violation raises :class:`TenantRLSConfigError`, which aborts startup
        in every environment (a security misconfiguration, not an outage).
        """
        await self.verify_tenant_rls()

    async def verify_tenant_rls(self) -> None:
        """Check the app (and system) role cannot escape RLS; no-op without it.

        Runs on throw-away ``NullPool`` engines, so it can be called from any
        entrypoint (API lifespan, Celery worker boot, CLIs) without leaving a
        pooled connection bound to that caller's event loop.
        """
        opts = self._rls_options
        if not opts.tenant_rls:
            return
        checks = [(self._engine.url, False)]
        if system_channel_configured(self.name):
            checks.append((get_system_engine(self.name).url, True))
        for url, system in checks:
            engine = create_async_engine(url, poolclass=NullPool)
            try:
                async with engine.connect() as conn:
                    await verify_tenant_rls_roles(conn, system=system)
            finally:
                await engine.dispose()

    async def tenant_rls_coverage(
        self, tables: list[str]
    ) -> tuple[list[str], list[str]]:
        """``(present, problems)``: tenant RLS on ``tables`` in this database.

        Every listed table that exists here must have RLS enabled + forced and
        the tenant-isolation policy; an instance without ``tenant_rls``
        reports each present table (the production profile requires it).
        Runs on a throw-away ``NullPool`` engine, like the role verification.
        """
        engine = create_async_engine(self._engine.url, poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                present, problems = await tenant_rls_coverage(conn, tables)
        finally:
            await engine.dispose()
        if not self._rls_options.tenant_rls and present:
            problems = [
                f"tenant_rls is off but it hosts TenantScoped table(s) {present}",
                *problems,
            ]
        return present, problems

    def _get_probe_engine(self) -> AsyncEngine:
        if self._probe_engine is None:
            timeout = min(
                settings.db_connect_timeout_seconds,
                settings.health_check_timeout_seconds,
            )
            connect_args = dbapi_adapter_of(self._engine).connect_args(
                connect_timeout=timeout,
                server_settings={},
            )
            pool_kw: dict[str, Any] = {}
            if dialect_name(self._engine) != "sqlite":
                pool_kw = {
                    "pool_size": 1,
                    "max_overflow": 0,
                    "pool_recycle": 1800,
                    "pool_use_lifo": True,
                    "pool_pre_ping": False,
                    "pool_timeout": timeout,
                }
            engine = create_async_engine(
                self._engine.url, connect_args=connect_args, **pool_kw
            )
            install_idle_ping(engine, -1.0)
            self._probe_engine = engine
        return self._probe_engine

    async def health(self) -> HealthResult:
        # Readiness must not queue behind saturated application requests.
        # A dedicated cached pool_size=1 engine isolates probes from request
        # and contract pools without paying TCP/TLS/SCRAM churn per probe.
        try:
            engine = self._get_probe_engine()
            async with asyncio.timeout(settings.health_check_timeout_seconds):
                for attempt in range(2):
                    try:
                        async with engine.connect() as conn:
                            await conn.execute(text("SELECT 1"))
                        break
                    except exc.DBAPIError as err:
                        if attempt == 0 and (
                            isinstance(err, exc.DisconnectionError)
                            or err.connection_invalidated
                        ):
                            continue
                        raise
            return HealthResult(status="ok")
        except Exception as exc_err:  # noqa: BLE001 - any failure is a failed probe
            # The type only: a driver error text can carry the URL (spec 2.4).
            return HealthResult(status="fail", details=health_failure_details(exc_err))

    async def isolation_identity(self) -> str | None:
        """``sqlalchemy:<sha256 of the store the URL names, 16 hex>``: never
        its credentials. The material is the backend, host (and the ``host``
        query parameter, a unix socket directory), port and database; for
        SQLite the absolute file path, and for an in-memory database a marker
        of this process and instance (two such databases share nothing)."""
        material = _isolation_material(self._engine.url, id(self._engine))
        return f"{self.driver}:{hashlib.sha256(material.encode()).hexdigest()[:16]}"

    async def release_pools(self) -> None:
        """Return this provider's pooled connections, keeping its engines
        (test seam: pooled asyncpg connections belong to the loop that opened
        them, see :func:`release_default_pools`)."""
        for engine in (self._engine, self._contract_engine, self._probe_engine):
            if engine is not None:
                await engine.dispose()

    async def aclose(self) -> None:
        if self._probe_engine is not None:
            probe_engine, self._probe_engine = self._probe_engine, None
            await probe_engine.dispose()
        if self._owns_engine:
            await _dispose_system_engine(self.name)
            await self._engine.dispose()
            if self._contract_engine is not None:
                await self._contract_engine.dispose()
        self._contract_engine = None
        self._contract_session_factory = None
        self._contract_resolved = True
        self._contract_factory = None


logger = logging.getLogger(__name__)

#: ``ConnectionPoolEntry.info`` key: monotonic time the connection was last
#: returned to the pool (absent = never used yet).
_LAST_USED_KEY = "sandloom_last_used"


#: The DBAPI adapters this driver ships (``design/infra-agnostic/spec.md``,
#: "Where driver code lives"); registered before any engine is built. Any
#: other DBAPI (psycopg) gets the plain path. A driver package's
#: adapter registered first for the same DBAPI is kept.
for _adapter in (ASYNCPG, AIOSQLITE):
    register_shipped_dbapi_adapter(_adapter)


def _dbapi(url: str) -> DbapiAdapter:
    """The DBAPI adapter of ``url`` (``postgresql+asyncpg`` -> asyncpg's)."""
    return dbapi_adapter(dbapi_of_url(url))


def _server_settings(
    url: str, extra: Mapping[str, str] | None = None
) -> dict[str, str]:
    """The server settings (statement and idle-in-transaction timeouts) the
    DBAPI sends when a connection opens (zero extra round trips); empty where
    it cannot."""
    return _dbapi(url).server_settings(
        statement_timeout_ms=settings.db_statement_timeout_ms,
        idle_in_transaction_timeout_ms=settings.db_idle_in_tx_timeout_ms,
        extra=extra,
    )


def install_idle_ping(engine: AsyncEngine, idle_seconds: float) -> None:
    """Ping a pooled connection on checkout only if it sat idle >= ``idle_seconds``.

    Replaces ``pool_pre_ping`` (3 round trips on EVERY checkout with asyncpg):
    a connection that served a request moments ago is handed out as is; one
    that idled long enough for a NAT/firewall/server timeout to have killed it
    is probed first (one round trip). A failed probe raises
    :class:`~sqlalchemy.exc.InvalidatePoolError` (a ``DisconnectionError``) — the
    pool reconnects this checkout transparently and recycles every older
    connection (they most likely died with it: a server restart / failover),
    exactly as ``pool_pre_ping`` did. Negative ``idle_seconds`` disables it.

    Independently of the idle time, a connection its DBAPI adapter already
    reports closed (asyncpg: its backend died while it sat in the pool and the
    close was processed) is replaced before it is handed out: an attribute
    read, no round trip (see :mod:`sandloom.core.sql_alchemy.dead_connection`
    for the one whose close is still in flight). The probe itself is the
    adapter's :meth:`~sandloom.core.sql_alchemy.dbapi.DbapiAdapter.ping`.
    """
    sync_engine = engine.sync_engine
    dialect = sync_engine.dialect
    ping = idle_seconds >= 0
    dbapi = dbapi_adapter_of(dialect)

    def _fresh(_dbapi_connection: Any, record: Any) -> None:
        # A just-opened connection is known good: its first checkout skips
        # the ping (as pool_pre_ping skipped "fresh" connections).
        record.info.pop(_LAST_USED_KEY, None)

    def _stamp(_dbapi_connection: Any, record: Any) -> None:
        record.info[_LAST_USED_KEY] = time.monotonic()

    def _checkout(dbapi_connection: Any, record: Any, _proxy: Any) -> None:
        if dbapi.connection_closed(dbapi_connection):
            # Died while idle: the pool replaces only this connection.
            _metrics.db_dead_connection_replaced_total.labels(phase="checkout").inc()
            raise exc.DisconnectionError("pooled connection closed while idle")
        if not ping:
            return
        last = record.info.get(_LAST_USED_KEY)
        if last is None or time.monotonic() - last < idle_seconds:
            return
        try:
            dbapi.ping(dbapi_connection, dialect)
        except Exception as error:  # any failure = dead link
            logger.info("idle pooled connection failed its ping; reconnecting")
            raise exc.InvalidatePoolError(
                f"idle connection ping failed: {error!r}"
            ) from error

    if ping:
        event.listen(sync_engine, "connect", _fresh)
        event.listen(sync_engine, "checkin", _stamp)
    if ping or CONNECTION_RECOVERY in dbapi.capabilities:
        event.listen(sync_engine, "checkout", _checkout)


def _refuse_old_servers(engine: AsyncEngine) -> None:
    """Refuse a server below its renderer's minimum version on the engine's
    first connection, before any statement runs (SANDLOOM-B030)."""

    @event.listens_for(engine.sync_engine, "first_connect")
    def _check(dbapi_connection: Any, connection_record: Any) -> None:
        check_server_version(engine.sync_engine.dialect)


def _pooled_engine(
    url: str,
    *,
    pool_size: int,
    max_overflow: int,
    server_settings: Mapping[str, str] | None = None,
) -> AsyncEngine:
    """An application pool: LIFO + idle-aware ping + server-side timeouts.

    ``pool_use_lifo`` keeps the hot connections hot (and lets surplus ones idle
    out), so the idle ping rarely fires under steady load. Server databases use
    :class:`LingeringQueuePool`: overflow connections linger for
    ``DB_POOL_OVERFLOW_LINGER_SECONDS`` instead of churning connect/close while
    load hovers above ``pool_size``.
    """
    problem = sqlite_url_problem(url)
    if problem is not None:
        raise SqliteUnavailable(problem)
    connect_args = _dbapi(url).connect_args(
        connect_timeout=settings.db_connect_timeout_seconds,
        server_settings=_server_settings(url, server_settings),
    )
    pool_kw: dict[str, Any] = {}
    if not is_sqlite_url(url):
        # A SQLite file keeps the dialect's own queue pool: no lingering
        # overflow, a connection is a file handle.
        pool_kw["poolclass"] = LingeringQueuePool
        pool_kw["overflow_linger_seconds"] = settings.db_pool_overflow_linger_seconds
        pool_kw["fair_barge_ms"] = settings.db_pool_fair_barge_ms
    engine = create_async_engine(
        url,
        future=True,
        echo=False,
        pool_pre_ping=False,
        pool_use_lifo=True,
        pool_recycle=1800,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_timeout=settings.db_pool_timeout,
        connect_args=connect_args,
        **pool_kw,
    )
    dbapi = dbapi_adapter_of(engine)
    dbapi.prepare_engine(engine, statement_timeout_ms=settings.db_statement_timeout_ms)
    install_idle_ping(engine, float(settings.db_pool_ping_idle_seconds))
    _refuse_old_servers(engine)
    install_reconnect_backoff(
        engine,
        base=settings.db_reconnect_base_seconds,
        cap=settings.db_reconnect_max_seconds,
        wait_timeout=settings.db_pool_timeout,
    )
    if dbapi.capabilities:
        # Verify (once per process) the private driver internals the round-trip
        # fast paths use; a mismatch warns + counts and they fall back.
        dbapi.verify()
        _driver_compat.session_connections_ok()
    # BEFORE the other dialect wrappers (read-only policy here, tenant_rls by the
    # caller): they run outside it and it only ever retries the statement.
    install_dead_connection_handling(engine)
    # One writer per request (spec §4.4): the cursor-boundary admission hook.
    install_write_admission(engine)
    if settings.db_read_only_sessions:
        from sandloom.core.sql_alchemy.read_only_policy import install_read_executor  # noqa: PLC0415 - cold: loaded with the first read-only UoW factory

        install_read_executor(engine)
    return engine


def _build_engine(url: str) -> AsyncEngine:
    return _pooled_engine(
        url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
    )


def _supports_contract_pool(url: str) -> bool:
    # SQLite's writers are serial: a second pool would only wait on the
    # first one's write lock (busy_timeout), so contract units share it.
    return not is_sqlite_url(url)


def _build_contract_engine(url: str, *, tenant_rls: bool = False) -> AsyncEngine:
    """Engine for contract calls' own UoWs: same URL, its own (smaller) pool."""
    extra: dict[str, str] = {}
    lock_timeout = settings.contract_db_lock_timeout_ms
    if lock_timeout:
        extra["lock_timeout"] = str(lock_timeout)
    engine = _pooled_engine(
        url,
        pool_size=settings.contract_db_pool_size,
        max_overflow=settings.contract_db_max_overflow,
        server_settings=extra,
    )
    if tenant_rls:
        install_tenant_rls(engine)
    return engine


#: Process-wide ``default`` engine / sessionmaker, built lazily from settings.
_default_engine: AsyncEngine | None = None
_default_sessionmaker: async_sessionmaker[AsyncSession] | None = None
#: Process-wide contract-pool engine of the ``default`` database (lazy).
_default_contract_engine: AsyncEngine | None = None


def get_default_contract_engine(*, tenant_rls: bool = False) -> AsyncEngine | None:
    """The ``default`` database's dedicated contract-pool engine (built once)."""
    global _default_contract_engine
    if not _supports_contract_pool(settings.database_url):
        return None
    if _default_contract_engine is None:
        _default_contract_engine = _build_contract_engine(
            settings.database_url, tenant_rls=tenant_rls
        )
    elif tenant_rls:
        # Built once per process, possibly for a registry without tenant_rls:
        # a later one enabling it must not inherit an RLS-less contract pool
        # (idempotent; the main default engine is treated the same way).
        install_tenant_rls(_default_contract_engine)
    return _default_contract_engine


def get_default_engine() -> AsyncEngine:
    """Return the process-wide ``default`` async engine (built once)."""
    global _default_engine
    if _default_engine is None:
        _default_engine = _build_engine(settings.database_url)
    return _default_engine


def get_default_sessionmaker() -> async_sessionmaker[AsyncSession]:
    """Return the sessionmaker bound to the ``default`` engine (built once)."""
    global _default_sessionmaker
    if _default_sessionmaker is None:
        _default_sessionmaker = async_sessionmaker(
            bind=get_default_engine(),
            class_=AsyncSession,
            sync_session_class=KernelSession,
            expire_on_commit=False,
        )
    return _default_sessionmaker


async def close_default_engine() -> None:
    """Dispose the process-wide ``default`` engine (idempotent)."""
    global _default_engine, _default_sessionmaker, _default_contract_engine
    await _dispose_system_engine(DEFAULT_INSTANCE)
    if _default_engine is not None:
        engine, _default_engine = _default_engine, None
        _default_sessionmaker = None
        await engine.dispose()
    if _default_contract_engine is not None:
        contract_engine, _default_contract_engine = _default_contract_engine, None
        await contract_engine.dispose()


async def release_default_pools() -> None:
    """Return the ``default`` engines' pooled connections (keep the engines).

    Test seam (``sandloom.core.testing``): pooled asyncpg connections belong to the
    event loop that opened them, and pytest-asyncio gives every test its own
    loop. Disposing the pools on the test's own loop closes them cleanly; the
    engine objects survive, so providers holding them reconnect on the next
    loop. Unlike :func:`close_default_engine` nothing is torn down for good.
    """
    for engine in (_default_engine, _default_contract_engine):
        if engine is not None:
            await engine.dispose()
    # The active application's database providers too: a provider rebuilt
    # after a reconfiguration (an override restored, a validation pass) owns
    # an engine of its own, which a later test would otherwise reuse with a
    # connection of a closed loop ("another operation is in progress",
    # "attached to a different loop").
    core = _runtime.get_active_core()
    if core is None:
        return
    try:
        providers = core.infra.all_built()
    except RuntimeError:  # no infrastructure registry wired
        return
    for provider in providers:
        release = getattr(provider, "release_pools", None)
        if release is not None:
            await release()


def build_disposable_engine(
    url: str, *, pool_size: int | None = None, max_overflow: int | None = None
) -> AsyncEngine:
    """A standalone, caller-owned engine (test harness schema/session work).

    Kept here so the driver stays the sole constructor of database engines;
    the caller disposes it. ``pool_size`` / ``max_overflow`` bound its pool
    (SQLAlchemy's defaults when omitted). An in-memory SQLite database is
    accepted here only: one connection shared by every checkout
    (``StaticPool``), so the test sees one database (SANDLOOM-B032).
    """
    problem = sqlite_url_problem(url, allow_memory=True)
    if problem is not None:
        raise SqliteUnavailable(problem)
    pool: dict[str, Any] = {}
    if is_sqlite_url(url) and in_memory(url):
        pool["poolclass"] = StaticPool
    else:
        if pool_size is not None:
            pool["pool_size"] = pool_size
        if max_overflow is not None:
            pool["max_overflow"] = max_overflow
    engine = create_async_engine(url, future=True, echo=False, **pool)
    dbapi_adapter_of(engine).prepare_engine(
        engine, statement_timeout_ms=settings.db_statement_timeout_ms
    )
    install_write_admission(engine)
    return engine


#: System channel per database instance: its DSN, and the lazily built engine.
#: Module-private on purpose: the system engine is NOT a provider attribute and
#: no DI / facade / capability path returns it; only the kernel's
#: ``sandloom.core.drivers.system_db`` reads it (``sandloom.core.drivers`` is
#: off-limits to business modules — the ``infra-imports`` architecture rule).
_system_urls: dict[str, str] = {}
_system_engines: dict[str, AsyncEngine] = {}
_system_sessionmakers: dict[str, async_sessionmaker[AsyncSession]] = {}
_stale_system_engines: dict[str, list[AsyncEngine]] = {}


class SystemChannelUnavailable(TenantRLSConfigError):
    """No system channel is configured for the requested database instance."""

    fatal_at_startup = True


def _validated_rls_options(
    name: str, options: Mapping[str, object]
) -> SQLAlchemyDatabaseOptions:
    opts = SQLAlchemyDatabaseOptions.model_validate(options)
    system_url = opts.system_url or (
        settings.database_system_url if name == DEFAULT_INSTANCE else None
    )
    if opts.system_url and not opts.tenant_rls:
        raise TenantRLSConfigError(
            f"database/{name}: system_url is set but tenant_rls is off; the "
            "system channel only exists for tenant_rls databases"
        )
    if opts.require_system_channel and not opts.tenant_rls:
        raise TenantRLSConfigError(
            f"database/{name}: require_system_channel needs tenant_rls: true"
        )
    if opts.require_system_channel and not system_url:
        raise SystemChannelUnavailable(
            f"database/{name}: require_system_channel is on but no system "
            "channel is configured; set "
            + (
                "DATABASE_SYSTEM_URL"
                if name == DEFAULT_INSTANCE
                else f'INFRA["database"]["{name}"]["system_url"]'
            )
            + " to the DSN of the dedicated system role (see "
            "docs/advanced/security-model.md, 'System channel')"
        )
    return opts.model_copy(update={"system_url": system_url})


def _stash_system_engine(name: str) -> None:
    _system_sessionmakers.pop(name, None)
    old = _system_engines.pop(name, None)
    if old is not None:
        _stale_system_engines.setdefault(name, []).append(old)


def _register_system_channel(name: str, opts: SQLAlchemyDatabaseOptions) -> None:
    if opts.tenant_rls and opts.system_url:
        if _system_urls.get(name) != opts.system_url:
            _system_urls[name] = opts.system_url
            _stash_system_engine(name)
    else:
        _system_urls.pop(name, None)
        _stash_system_engine(name)


def system_channel_configured(name: str = DEFAULT_INSTANCE) -> bool:
    """True if database instance ``name`` has a system channel."""
    return name in _system_urls


def get_system_engine(name: str = DEFAULT_INSTANCE) -> AsyncEngine:
    """The system-channel engine of database instance ``name`` (built once).

    Kernel-internal (``sandloom.core.drivers.system_db``). Logged in as the
    system role, its own small pool, the RLS hook installed (``sandloom.tenant_id``
    follows the context, so tables WITHOUT a ``system_access`` policy stay
    tenant-scoped).
    """
    url = _system_urls.get(name)
    if url is None:
        raise SystemChannelUnavailable(
            f"database/{name} has no system channel: enable tenant_rls and set "
            + (
                "DATABASE_SYSTEM_URL"
                if name == DEFAULT_INSTANCE
                else f'INFRA["database"]["{name}"]["system_url"]'
            )
        )
    engine = _system_engines.get(name)
    if engine is None:
        engine = _pooled_engine(url, pool_size=2, max_overflow=2)
        install_tenant_rls(engine, system=True)
        _system_engines[name] = engine
        _system_sessionmakers[name] = async_sessionmaker(
            bind=engine,
            class_=AsyncSession,
            sync_session_class=KernelSession,
            expire_on_commit=False,
        )
    return engine


async def _dispose_system_engine(name: str) -> None:
    _system_sessionmakers.pop(name, None)
    engines: list[AsyncEngine] = _stale_system_engines.pop(name, [])
    engine = _system_engines.pop(name, None)
    if engine is not None:
        engines.append(engine)
    for eng in engines:
        await eng.dispose()


def create_sqlalchemy_database(cfg: InstanceConfig) -> SQLAlchemyDatabaseProvider:
    """Driver factory for ``database`` capability / ``sqlalchemy`` driver."""
    return _build_sqlalchemy_database(SQLAlchemyDatabaseProvider, cfg)


def _build_sqlalchemy_database(cls: type[_D], cfg: InstanceConfig) -> _D:
    """``cls`` over the engine the instance's options describe (so a
    subclass's ``from_config`` returns the subclass)."""
    url = str(cfg.options.get("url") or settings.database_url)
    sqlite_problem = sqlite_url_problem(url)
    if sqlite_problem is not None:
        raise SqliteUnavailable(f"database/{cfg.name}: {sqlite_problem}")
    problem = row_security_problem(
        cfg.name,
        url,
        cfg.options,
        system_url=(
            settings.database_system_url if cfg.name == DEFAULT_INSTANCE else None
        ),
    )
    if problem is not None:
        raise RowSecurityUnavailable(problem)
    rls_options = _validated_rls_options(cfg.name, cfg.options)
    tenant_rls = rls_options.tenant_rls
    _register_system_channel(cfg.name, rls_options)

    # Reuse the one process-wide engine for the canonical default DB so we keep
    # a single connection pool (and a single injection seam).
    if cfg.name == DEFAULT_INSTANCE and url == settings.database_url:
        if tenant_rls:
            install_tenant_rls(get_default_engine())
        return cls(
            name=cfg.name,
            driver=cfg.driver,
            options=dict(cfg.options),
            engine=get_default_engine(),
            session_factory=get_default_sessionmaker(),
            # The shared process-wide engine is disposed via close_default_engine
            # (main's lifecycle), not the registry, to avoid double-dispose.
            owns_engine=False,
            contract_engine=lambda: get_default_contract_engine(tenant_rls=tenant_rls),
        )

    engine = _build_engine(url)
    if tenant_rls:
        install_tenant_rls(engine)
    session_factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        sync_session_class=KernelSession,
        expire_on_commit=False,
    )
    return cls(
        name=cfg.name,
        driver=cfg.driver,
        options=dict(cfg.options),
        engine=engine,
        session_factory=session_factory,
        owns_engine=True,
        contract_engine=lambda: (
            _build_contract_engine(url, tenant_rls=tenant_rls)
            if _supports_contract_pool(url)
            else None
        ),
    )


__all__ = [
    "SQLAlchemyDatabaseProvider",
    "SQLAlchemyDatabaseOptions",
    "create_sqlalchemy_database",
    "sqlalchemy_db_features",
    "get_default_engine",
    "get_default_sessionmaker",
    "get_default_contract_engine",
    "close_default_engine",
    "release_default_pools",
    "build_disposable_engine",
    "install_idle_ping",
    "SystemChannelUnavailable",
    "get_system_engine",
    "system_channel_configured",
]
