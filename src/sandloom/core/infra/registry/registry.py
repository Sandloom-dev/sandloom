"""Thin InfraRegistry facade delegating to composed collaborators."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

from sandloom.core.descriptors import HealthResult
from sandloom.core.infra.config import (
    DEFAULT_INSTANCE,
    InfraConfig,
    InstanceConfig,
    SettingsFill,
)
from sandloom.core.infra.ports._base import (
    CapabilitySpec,
    DriverTier,
    InfraProvider,
)
from sandloom.core.infra.registry.catalog import (
    DriverCatalog,
    DriverFactory,
    DriverRegistration,
)
from sandloom.core.infra.registry.config_state import ConfigState, InstanceSnapshot
from sandloom.core.infra.registry.errors import (
    CapabilityError,
    DriverUnavailableError,
    _import_failure,
    _refuse_development_only,
    _refuse_experimental_driver,
)
from sandloom.core.infra.registry.lifecycle import ProviderLifecycle
from sandloom.core.infra.registry.plugins import installed_plugin_names

if TYPE_CHECKING:
    from sandloom.core.descriptors import CapabilityRequirement


class InfraRegistry:
    """Holds drivers + configuration and resolves provider instances."""

    def __init__(
        self, config: InfraConfig | None = None, *, strict_capabilities: bool = False
    ) -> None:
        self._catalog = DriverCatalog(
            is_strict=lambda: self._config_state.strict,
            policy_for=lambda cap: self._config_state.policy_for(cap),
        )
        self._config_state = ConfigState(
            config,
            strict_capabilities=strict_capabilities,
            catalog=self._catalog,
        )
        self._lifecycle = ProviderLifecycle(
            catalog=self._catalog,
            config_state=self._config_state,
            refuse_development_only=lambda cfg, reg: self._refuse_development_only(
                cfg, reg
            ),
            provider_lookup=lambda capability, name: self.provider(capability, name),
        )

    @property
    def _config(self) -> InfraConfig:
        return self._config_state.config

    @_config.setter
    def _config(self, value: InfraConfig) -> None:
        self._config_state.config = value

    @property
    def _providers(self) -> dict[tuple[str, str], InfraProvider]:
        return self._lifecycle.providers

    @_providers.setter
    def _providers(self, value: dict[tuple[str, str], InfraProvider]) -> None:
        self._lifecycle.providers = value

    def set_policy(self, capability: str, **policy: Callable[[], bool]) -> None:
        """The kernel's policy for ``capability``'s drivers: each ``name=hook`` is
        passed as that constructor argument to a provider class that declares a
        parameter of the name (the keyed ``atomic_store`` and ``lease`` take
        ``assume_allowed``, spec 13 item 45), whether the class comes from an
        entry point or a lazy row. A class without the parameter is built by
        its ``from_config`` as before. The hook is called by the driver, when
        it needs the answer, never here."""
        self._config_state.set_policy(capability, **policy)

    def register_driver_package(
        self, capability: str, driver: str, *, package: str, install: str
    ) -> None:
        """Name the package (its top-level import name) that ships
        ``capability/driver``, so an instance that selects the driver while the
        package is not installed is refused with the install hint
        (SANDLOOM-B037) instead of as an unknown driver. The package registers
        the driver itself (entry point ``sandloom.drivers``); this registers no
        driver."""
        self._catalog.register_driver_package(
            capability, driver, package=package, install=install
        )

    # ------------------------------------------------------------------ #
    # Capability registration
    # ------------------------------------------------------------------ #
    def register_capability(self, spec: CapabilitySpec) -> None:
        """Register (or idempotently re-register) a capability spec.

        Re-registering the SAME spec (same contract + version) is a no-op so
        bootstrap can run more than once. Re-registering with a DIFFERENT
        contract or version is a conflict (two plugins claim the same name).
        """
        self._catalog.register_capability(spec)

    def capability_spec(self, capability: str) -> CapabilitySpec | None:
        """Return the registered spec for a capability, or None."""
        return self._catalog.capability_spec(capability)

    def _check_experimental_driver(
        self, capability: str, driver: str | None = None
    ) -> None:
        """Raise :class:`ExperimentalCapabilityError` for a driver-less experiment."""
        self._catalog.check_experimental_driver(capability, driver)

    def capabilities(self) -> list[CapabilitySpec]:
        """Return all registered capability specs (sorted by name)."""
        return self._catalog.capabilities()

    # ------------------------------------------------------------------ #
    # Driver & config registration
    # ------------------------------------------------------------------ #
    def register_driver(
        self,
        capability: str,
        driver: str,
        factory: DriverFactory | type[InfraProvider] | str,
        *,
        features: frozenset[str] | set[str] | None = None,
        config_schema: type[Any] | None = None,
        capability_version: str | None = None,
        sql_dialects: frozenset[str] | set[str] | None = None,
        requires: Iterable[str] = (),
        install: str = "",
        build: DriverFactory | None = None,
        delivered_by: str = "",
        tier: DriverTier = "experimental",
    ) -> None:
        """Register a driver for a capability (idempotent override)."""
        self._catalog.register_driver(
            capability,
            driver,
            factory,
            features=features,
            config_schema=config_schema,
            capability_version=capability_version,
            sql_dialects=sql_dialects,
            requires=requires,
            install=install,
            build=build,
            delivered_by=delivered_by,
            tier=tier,
        )

    def _with_class(
        self,
        capability: str,
        driver: str,
        registration: DriverRegistration,
        provider_class: object,
    ) -> DriverRegistration:
        return self._catalog.with_class(
            capability, driver, registration, provider_class
        )

    def _class_factory(
        self, capability: str, provider_class: type[InfraProvider]
    ) -> DriverFactory:
        return self._catalog.class_factory(capability, provider_class)

    def _registration(self, capability: str, driver: str) -> DriverRegistration | None:
        return self._catalog.registration(capability, driver)

    def driver_class(self, capability: str, driver: str) -> type[InfraProvider] | None:
        """The provider class of a registered driver (importing a lazy target),
        ``None`` for an unknown driver or a plain factory."""
        return self._catalog.driver_class(capability, driver)

    def settings_fill(self, capability: str, driver: str) -> SettingsFill | None:
        """The flat-settings fill a registered driver's class declares
        (``InfraProvider.settings_fill``): what :func:`fill_driver_defaults`
        asks per instance. ``None`` for a driver that is not registered, a plain
        factory, a class declaring none, and a driver whose packages are not
        installed: its class is not imported, and the refusal of an instance
        that cannot run is :meth:`validate`'s (SANDLOOM-B037), not the fill's."""
        return self._catalog.settings_fill(capability, driver)

    def _installed_class(
        self, capability: str, driver: str
    ) -> type[InfraProvider] | None:
        return self._catalog.installed_class(capability, driver)

    def _open_order(self) -> list[tuple[str, str]]:
        return self._config_state.open_order()

    def has_driver(self, capability: str, driver: str) -> bool:
        return self._catalog.has_driver(capability, driver)

    def driver_target(self, capability: str, driver: str) -> str | None:
        """The lazy ``"module:Class"`` target a driver was pre-registered with
        (``None`` for a class or a plain factory, or an unknown driver)."""
        return self._catalog.driver_target(capability, driver)

    def driver_tier(self, capability: str, driver: str) -> DriverTier | None:
        """The tier of a registered driver, read from its registration
        (build-free: no class is imported); ``None`` when none is registered."""
        return self._catalog.driver_tier(capability, driver)

    # ------------------------------------------------------------------ #
    # Availability and use (build-free)
    # ------------------------------------------------------------------ #
    def _is_installed(self, name: str) -> bool:
        return self._catalog.is_installed(name)

    def missing_packages(
        self, capability: str, name: str = DEFAULT_INSTANCE
    ) -> tuple[str, ...]:
        """The import names instance ``capability/name``'s driver needs and
        this environment lacks, build-free; empty when the instance or its
        driver is not configured (other checks say so)."""
        return self._config_state.missing_packages(capability, name)

    def _refuse_unless_implicit(
        self,
        capability: str,
        name: str,
        cfg: InstanceConfig,
        unavailable: list[DriverUnavailableError],
    ) -> None:
        self._config_state.refuse_unless_implicit(capability, name, cfg, unavailable)

    def _target_package_missing(self, capability: str, name: str) -> bool:
        return self._config_state.target_package_missing(capability, name)

    def _unavailable(
        self,
        capability: str,
        name: str,
        *,
        features: frozenset[str] | None = None,
    ) -> DriverUnavailableError | None:
        return self._config_state.unavailable(capability, name, features=features)

    def _not_runnable(
        self, capability: str, name: str, cfg: InstanceConfig
    ) -> DriverUnavailableError | None:
        return self._config_state.not_runnable(capability, name, cfg)

    def _package_absent(
        self,
        capability: str,
        name: str,
        cfg: InstanceConfig,
        features: frozenset[str] | None = None,
    ) -> DriverUnavailableError | None:
        return self._catalog.package_absent(capability, name, cfg, features)

    def require_instances(self, required: Iterable[tuple[str, str]]) -> None:
        """Refuse (SANDLOOM-B037) every instance the process cannot start
        without that nothing selects, or whose driver cannot run here."""
        self._config_state.require_instances(required)

    def _import_failure(
        self,
        capability: str,
        name: str,
        cfg: InstanceConfig,
        registration: DriverRegistration,
        exc: ImportError,
    ) -> DriverUnavailableError:
        return _import_failure(capability, name, cfg, registration, exc)

    def use_kernel_instance(self, capability: str, name: str) -> None:
        """Mark a configured instance as used by the kernel of this process, so
        :meth:`aopen_all` and :meth:`health_all` open and probe it like a module
        requirement's (a module cannot name a kernel-only capability). An
        instance that is not configured is left alone."""
        self._config_state.use_kernel_instance(capability, name)

    def in_use(self, capability: str, name: str = DEFAULT_INSTANCE) -> bool:
        """Whether something requires instance ``capability/name``."""
        return self._config_state.in_use(capability, name)

    def _unused(self, capability: str, name: str) -> bool:
        return self._config_state.is_unused(capability, name)

    def set_config(self, config: InfraConfig) -> None:
        """Replace the configuration (clears any built providers).

        A configuration that names a removed driver is refused whole: the
        registry keeps the one it had."""
        self._config_state.set_config(config)
        self._lifecycle.retire_all()

    def configure_instance(self, config: InstanceConfig) -> None:
        """Add/override a single named instance (clears its cached provider)."""
        self._config_state.configure_instance(config)
        self._lifecycle.retire_one((config.capability, config.name))

    def instance_config(
        self, capability: str, name: str = DEFAULT_INSTANCE
    ) -> InstanceConfig | None:
        """The configuration of one named instance, or ``None``."""
        return self._config_state.instance_config(capability, name)

    def snapshot_instance(
        self, capability: str, name: str = DEFAULT_INSTANCE
    ) -> InstanceSnapshot:
        """Capture one instance's configuration AND built provider (if any)."""
        return self._lifecycle.snapshot_instance(capability, name)

    def restore_instance(self, snapshot: InstanceSnapshot) -> InfraProvider | None:
        """Put back a :meth:`snapshot_instance`; returns the provider it displaced."""
        return self._lifecycle.restore_instance(snapshot)

    # ------------------------------------------------------------------ #
    # Resolution
    # ------------------------------------------------------------------ #
    def advertised_features(
        self, capability: str, name: str = DEFAULT_INSTANCE
    ) -> frozenset[str] | None:
        """The features instance ``capability/name`` advertises, build-free."""
        return self._config_state.advertised_features(capability, name)

    def sql_dialects(
        self, capability: str, name: str = DEFAULT_INSTANCE
    ) -> tuple[str, frozenset[str]] | None:
        """``(driver, the SQL dialects it serves)`` for instance ``capability/name``."""
        return self._config_state.sql_dialects(capability, name)

    def instances(self, capability: str) -> list[str]:
        """Return configured instance names for a capability."""
        return self._config_state.instances(capability)

    def declared_features(
        self, capability: str, instance: str = DEFAULT_INSTANCE
    ) -> frozenset[str] | None:
        """The features the configured ``instance`` advertises, build-free."""
        return self._config_state.advertised_features(capability, instance)

    def provider(self, capability: str, name: str = DEFAULT_INSTANCE) -> InfraProvider:
        """Return (building+caching on first use) a provider instance."""
        return self._lifecycle.provider(capability, name)

    def resolve(
        self,
        capability: str,
        name: str = DEFAULT_INSTANCE,
        *,
        features: frozenset[str] | None = None,
        contract: type | None = None,
        version: str | None = None,
    ) -> InfraProvider:
        """Resolve a provider, enforcing the contract and required features."""
        return self._lifecycle.resolve(
            capability, name, features=features, contract=contract, version=version
        )

    def validate_requirement(
        self,
        capability: str,
        instance: str = DEFAULT_INSTANCE,
        *,
        features: frozenset[str] | None = None,
        version: str | None = None,
    ) -> None:
        """Validate that a requirement CAN be satisfied — without building."""
        self._config_state.validate_requirement(
            capability, instance, features=features, version=version
        )

    def check_module_requirements(
        self, module: str, requirements: Iterable[CapabilityRequirement]
    ) -> list[tuple[CapabilityRequirement, Exception]]:
        """Validate a module's capability requirements, build-free."""
        return self._config_state.check_module_requirements(module, requirements)

    def _describe_unmet(self, req: CapabilityRequirement, exc: CapabilityError) -> str:
        return self._config_state.describe_unmet(req, exc)

    # ------------------------------------------------------------------ #
    # Contract / feature / config validation
    # ------------------------------------------------------------------ #
    def _check_contract(
        self, capability: str, name: str, provider: InfraProvider
    ) -> None:
        self._config_state.check_contract(capability, name, provider)

    @staticmethod
    def _check_declared_features(
        name: str,
        cfg: InstanceConfig,
        registration: DriverRegistration,
        provider: InfraProvider,
    ) -> None:
        ConfigState.check_declared_features(name, cfg, registration, provider)

    def _check_features(
        self,
        capability: str,
        name: str,
        provider: InfraProvider,
        required: frozenset[str],
    ) -> None:
        self._config_state.check_features(capability, name, provider, required)

    @staticmethod
    def _refuse_development_only(
        cfg: InstanceConfig, registration: DriverRegistration
    ) -> None:
        """A ``development_only`` driver is refused in production, with no
        accepted risk to lift it (spec 2.3, SANDLOOM-B022)."""
        _refuse_development_only(cfg, registration)

    @staticmethod
    def _refuse_experimental_driver(
        cfg: InstanceConfig, registration: DriverRegistration
    ) -> None:
        """An ``experimental`` driver is refused in production unless the risk
        ``experimental_driver`` is accepted (spec 2.5, SANDLOOM-B023)."""
        _refuse_experimental_driver(cfg, registration)

    def _validate_options(
        self, capability: str, cfg: InstanceConfig, registration: DriverRegistration
    ) -> None:
        self._config_state.validate_options(capability, cfg, registration)

    def all_built(self) -> list[InfraProvider]:
        """Return providers that have actually been instantiated."""
        return self._lifecycle.all_built()

    def validate(self) -> None:
        """Fail fast at startup on any unbuildable infrastructure instance."""
        self._config_state.validate(
            refuse_development_only=lambda cfg, reg: self._refuse_development_only(
                cfg, reg
            )
        )

    def _validate_instance(
        self,
        capability: str,
        name: str,
        cfg: InstanceConfig,
        missing: list[str],
        unavailable: list[DriverUnavailableError],
    ) -> None:
        self._config_state.validate_instance(
            capability,
            name,
            cfg,
            missing,
            unavailable,
            refuse_development_only=lambda c, r: self._refuse_development_only(c, r),
        )

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    async def health_all(
        self, *, skip: frozenset[str] = frozenset()
    ) -> dict[str, HealthResult]:
        """Health-probe every instance in use (builds them as needed)."""
        return await self._lifecycle.health_all(skip=skip)

    async def aopen_all(self, *, strict: bool = False) -> None:
        """Eagerly build and ``aopen()`` every configured instance."""
        await self._lifecycle.aopen_all(strict=strict)

    async def _open_one(
        self, capability: str, name: str, *, strict: bool
    ) -> tuple[str, bool] | None:
        return await self._lifecycle.open_one(capability, name, strict=strict)

    async def aclose_all(self) -> None:
        """Close every built provider (best-effort, never raises)."""
        await self._lifecycle.aclose_all()

    async def aclose_shared(self) -> None:
        """Close what each loaded driver keeps for the whole process."""
        await self._lifecycle.aclose_shared()

    async def _close_retired(self) -> None:
        await self._lifecycle.close_retired()

    # ------------------------------------------------------------------ #
    # Diagnostics
    # ------------------------------------------------------------------ #
    def describe(self) -> dict[str, Any]:
        """Return a JSON-serializable snapshot for diagnostics endpoints.

        Each instance says whether it was synthesized (``implicit``), whether
        something requires it (``in_use``; a synthesized one nothing requires
        carries ``status: "unused"`` and is never probed) and, build-free,
        which packages its driver lacks (``missing_packages``).
        """
        providers = self._lifecycle.providers
        return {
            "capabilities": {
                spec.name: {
                    "version": spec.version,
                    "major": spec.major,
                    "contract": spec.provider_contract.__name__,
                    "features": sorted(spec.features),
                    "description": spec.description,
                    "stability": spec.stability,
                    "drivers": self._catalog.driver_names_for(spec.name),
                }
                for spec in self.capabilities()
            },
            "drivers": self._catalog.all_driver_keys(),
            "driver_tiers": self._catalog.driver_tiers(),
            "installed_driver_packages": installed_plugin_names(),
            "instances": {
                cap: {
                    name: {
                        "driver": cfg.driver,
                        "tier": self.driver_tier(cap, cfg.driver),
                        "built": (cap, name) in providers,
                        "implicit": cfg.implicit,
                        "in_use": self.in_use(cap, name),
                        **({} if self.in_use(cap, name) else {"status": "unused"}),
                        **(
                            {"missing_packages": list(missing)}
                            if (missing := self.missing_packages(cap, name))
                            else {}
                        ),
                        **(
                            {"features": sorted(providers[(cap, name)].features())}
                            if (cap, name) in providers
                            else {}
                        ),
                    }
                    for name, cfg in insts.items()
                }
                for cap, insts in self._config_state.config.items()
            },
        }
