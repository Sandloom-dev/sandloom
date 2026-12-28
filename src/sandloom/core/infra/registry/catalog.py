"""Capability and driver catalog plus build-free package availability."""

from __future__ import annotations

import dataclasses
import importlib.util
import inspect
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from sandloom.core.infra.config import InstanceConfig, SettingsFill
from sandloom.core.infra.ports._base import (
    DRIVER_TIERS,
    CapabilitySpec,
    DriverTier,
    InfraProvider,
    version_major,
)
from sandloom.core.infra.registry.errors import (
    CapabilityConflictError,
    DriverUnavailableError,
    ExperimentalCapabilityError,
    FeatureUnsupportedError,
    UnknownCapabilityError,
    _install_fix,
)
from sandloom.core.infra.registry.plugins import _import_target, check_driver_class

logger = logging.getLogger("sandloom.core.infra")

#: A driver factory turns an instance config into a live provider.
DriverFactory = Callable[[InstanceConfig], InfraProvider]


def versions_compatible(registered: str, required: str) -> bool:
    """True if ``required`` is satisfied by the ``registered`` spec version.

    Compatible iff the MAJOR components match (``v1`` requirement satisfied by
    ``v1``/``v1.2``, but not ``v2``). If either version is unparseable we fall
    back to exact-string equality — the safe, conservative behaviour.

    The rule this relies on (ADR-0011, rules 4 and 5): every version of one
    major has the same required methods, pinned per version by a test. A
    minor version never adds an obligation; what only some drivers can do is
    a declared feature, checked on its own (``supported_features``, the
    requirement's ``features``), never inferred from a version number.
    """
    req_major = version_major(required)
    reg_major = version_major(registered)
    if req_major is None or reg_major is None:
        return registered == required
    return req_major == reg_major


@dataclass(frozen=True)
class DriverRegistration:
    """A registered driver: its factory plus build-free metadata.

    A driver is registered by its provider class (``provider_class``), or as a
    lazy ``"module:Class"`` ``target`` imported only when an instance selects
    it (the built-ins, as entry points are: ADR-0011 decision 2). The class
    declares its features once (``features_for(options)``), its options schema
    and its contract major; the registry reads them to preflight a requirement
    WITHOUT building the provider: no engine/client/pool created, no network
    I/O. A plain ``factory`` with no class (a test double) declares its
    ``features`` here instead.
    """

    factory: DriverFactory | None = None
    features: frozenset[str] = field(default_factory=frozenset)
    config_schema: type[Any] | None = None
    # The provider class, once known: features, schema and factory come from it.
    provider_class: type[InfraProvider] | None = None
    # ``"package.module:Class"``, imported when an instance selects the driver.
    target: str | None = None
    # The slice that delivers a pre-registered target not in this build yet.
    delivered_by: str = ""
    # The SQLAlchemy dialect names a database driver serves (``postgresql``):
    # startup checks that an instance's URL names one of them and that a SQL
    # dialect renderer exists for it (SANDLOOM-B024). Empty for non-SQL drivers.
    sql_dialects: frozenset[str] = field(default_factory=frozenset)
    # The top-level import names the driver needs at build time (``celery``,
    # for one) and how to install them. The preflight checks them with
    # ``importlib.util.find_spec``: nothing imported, no network. A built-in
    # driver is registered whether or not its package is installed, so this
    # is how a registered driver is told from a usable one (SANDLOOM-B037).
    requires: tuple[str, ...] = ()
    install: str = ""
    # How far the driver has been proven (spec 2.5): the registry, doctor,
    # /diagnostics/infra and the production check read it here, never on the
    # class. A built-in states it in ``register_driver(..., tier=)``, an entry
    # point through its class attribute ``tier``.
    tier: DriverTier = "experimental"

    def features_for(self, options: Mapping[str, Any]) -> frozenset[str]:
        """The features an instance with ``options`` declares, build-free:
        what the class's ``features_for`` answers within its
        ``supported_features`` (itself within the spec's features, checked at
        load), so a driver never claims a feature it did not declare."""
        cls = self.provider_class
        if cls is not None:
            return frozenset(cls.features_for(options)) & cls.supported_features
        return self.features


class DriverCatalog:
    """Owns registered capabilities, drivers, known packages, loaded classes,
    and package-availability checks."""

    def __init__(
        self,
        *,
        is_strict: Callable[[], bool],
        policy_for: Callable[[str], Mapping[str, Callable[[], bool]]],
    ) -> None:
        self._is_strict = is_strict
        self._policy_for = policy_for
        # capability name -> spec (versioned contract). A capability with no
        # registered spec still resolves (a lenient registry built directly in
        # a test needs no specs) — the contract/feature checks are skipped
        # when the spec is absent.
        self._capabilities: dict[str, CapabilitySpec] = {}
        # (capability, driver) -> registration (factory + features + schema)
        self._drivers: dict[tuple[str, str], DriverRegistration] = {}
        # (capability, driver) -> (distribution, install command) of a driver
        # package the kernel knows by name (see :meth:`register_driver_package`).
        self._driver_packages: dict[tuple[str, str], tuple[str, str]] = {}
        # Every provider class loaded in this process, kept when a later
        # register_driver replaces its registration: aclose_shared asks each once.
        self._loaded_classes: set[type[InfraProvider]] = set()
        # import name -> installed (find_spec answers once per process).
        self._installed: dict[str, bool] = {}

    def register_driver_package(
        self, capability: str, driver: str, *, package: str, install: str
    ) -> None:
        """Name the package (its top-level import name) that ships
        ``capability/driver``, so an instance that selects the driver while the
        package is not installed is refused with the install hint
        (SANDLOOM-B037) instead of as an unknown driver."""
        if not package.isidentifier():
            raise ValueError(
                f"Driver {capability}/{driver}: package= is a top-level import "
                f"name, got {package!r}"
            )
        self._driver_packages[(capability, driver)] = (package, install)

    def register_capability(self, spec: CapabilitySpec) -> None:
        """Register (or idempotently re-register) a capability spec."""
        existing = self._capabilities.get(spec.name)
        if existing is not None and (
            existing.provider_contract is not spec.provider_contract
            or existing.version != spec.version
            or existing.major != spec.major
            or existing.kernel_only != spec.kernel_only
        ):
            raise CapabilityConflictError(
                f"Capability {spec.name!r} already registered as "
                f"{existing.provider_contract.__name__} {existing.version}; "
                f"refusing to override with {spec.provider_contract.__name__} "
                f"{spec.version}",
                fix="rename the new capability, or ensure only one plugin registers it",
            )
        self._capabilities[spec.name] = spec

    def capability_spec(self, capability: str) -> CapabilitySpec | None:
        """Return the registered spec for a capability, or None."""
        return self._capabilities.get(capability)

    def capabilities(self) -> list[CapabilitySpec]:
        """Return all registered capability specs (sorted by name)."""
        return [self._capabilities[name] for name in sorted(self._capabilities)]

    def check_experimental_driver(
        self, capability: str, driver: str | None = None
    ) -> None:
        """Raise :class:`ExperimentalCapabilityError` for a driver-less experiment."""
        spec = self._capabilities.get(capability)
        if spec is None or not spec.is_experimental:
            return
        if driver is None:
            if any(c == capability for (c, _d) in self._drivers):
                return
            detail = "no driver is registered for it"
        else:
            if (capability, driver) in self._drivers:
                return
            detail = f"its configured driver {driver!r} is not registered"
        raise ExperimentalCapabilityError(
            f"Capability {capability!r} is EXPERIMENTAL and {detail}: core ships "
            "only the contract (no driver), and the contract may still change",
            fix=f"install a driver package for {capability!r} (an entry point "
            f"'{capability}.<driver>' in the 'sandloom.drivers' group) and configure "
            f"INFRA[{capability!r}][<name>], or avoid depending on this "
            "experimental capability",
        )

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
        if tier not in DRIVER_TIERS:
            raise ValueError(
                f"Driver {capability}/{driver}: tier= is one of "
                f"{', '.join(DRIVER_TIERS)}, got {tier!r}"
            )
        needed = tuple(requires)
        dotted = [name for name in needed if not name or "." in name]
        if dotted:
            # find_spec of a dotted name imports its parent: only top-level
            # names keep the availability check import-free.
            raise ValueError(
                f"Driver {capability}/{driver}: requires= takes top-level import "
                f"names, got {dotted}"
            )
        feats = frozenset(features or ())
        registered = self._capabilities.get(capability)
        if (
            capability_version is not None
            and registered is not None
            and not versions_compatible(registered.version, capability_version)
        ):
            raise CapabilityConflictError(
                f"Driver {capability}/{driver} was written for "
                f"{capability_version}, but the capability is {registered.version}",
                fix="update the driver to the capability's current contract",
            )
        if self._is_strict():
            spec = self._capabilities.get(capability)
            if spec is None:
                raise UnknownCapabilityError(
                    f"Cannot register driver {driver!r}: capability "
                    f"{capability!r} has no registered spec",
                    fix="register_capability(...) before its drivers",
                )
            unknown = feats - spec.features
            if unknown:
                raise FeatureUnsupportedError(
                    f"Driver {capability}/{driver} declares feature(s) "
                    f"{spec.unknown_features_hint(unknown)} not defined by "
                    f"capability {capability!r} (known: {sorted(spec.features)})",
                    fix="add the feature to the CapabilitySpec or drop it",
                )
        key = (capability, driver)
        if key in self._drivers:
            logger.debug("[infra] overriding driver %s/%s", capability, driver)
        registration = DriverRegistration(
            factory=build,
            features=feats,
            config_schema=config_schema,
            sql_dialects=frozenset(sql_dialects or ()),
            requires=needed,
            install=install,
            delivered_by=delivered_by,
            tier=tier,
        )
        if isinstance(factory, str):
            registration = dataclasses.replace(registration, target=factory)
        elif isinstance(factory, type):
            registration = self.with_class(capability, driver, registration, factory)
        else:
            registration = dataclasses.replace(registration, factory=factory)
        self._drivers[key] = registration

    def with_class(
        self,
        capability: str,
        driver: str,
        registration: DriverRegistration,
        provider_class: object,
    ) -> DriverRegistration:
        """``registration`` completed from its checked provider class."""
        checked = check_driver_class(
            f"{capability}.{driver}", provider_class, self._capabilities.get(capability)
        )
        self._loaded_classes.add(checked)
        return dataclasses.replace(
            registration,
            provider_class=checked,
            factory=registration.factory or self.class_factory(capability, checked),
            config_schema=checked.options_schema or registration.config_schema,
        )

    def class_factory(
        self, capability: str, provider_class: type[InfraProvider]
    ) -> DriverFactory:
        """The factory of a class without a ``build``: its ``from_config``, or,
        when the kernel has a policy for the capability the class takes as
        constructor arguments, the constructor with them."""

        def build(cfg: InstanceConfig) -> InfraProvider:
            policy = self._policy_for(capability)
            parameters = inspect.signature(provider_class).parameters
            hooks = {arg: hook for arg, hook in policy.items() if arg in parameters}
            if not hooks:
                return provider_class.from_config(cfg)
            constructor: Any = provider_class
            provider: InfraProvider = constructor(
                name=cfg.name, driver=cfg.driver, options=dict(cfg.options), **hooks
            )
            return provider

        return build

    def registration(self, capability: str, driver: str) -> DriverRegistration | None:
        """The registration of ``capability/driver`` with its class loaded."""
        registration = self._drivers.get((capability, driver))
        if registration is None or registration.target is None:
            return registration
        if registration.provider_class is not None:
            return registration
        loaded = self.with_class(
            capability,
            driver,
            registration,
            _import_target(capability, driver, registration),
        )
        self._drivers[(capability, driver)] = loaded
        return loaded

    def raw_registration(
        self, capability: str, driver: str
    ) -> DriverRegistration | None:
        """The registration of ``capability/driver`` without importing a lazy target."""
        return self._drivers.get((capability, driver))

    def driver_class(self, capability: str, driver: str) -> type[InfraProvider] | None:
        """The provider class of a registered driver (importing a lazy target)."""
        registration = self.registration(capability, driver)
        return registration.provider_class if registration is not None else None

    def settings_fill(self, capability: str, driver: str) -> SettingsFill | None:
        """The flat-settings fill a registered driver's class declares."""
        provider_class = self.installed_class(capability, driver)
        return provider_class.settings_fill if provider_class is not None else None

    def installed_class(
        self, capability: str, driver: str
    ) -> type[InfraProvider] | None:
        """The class of a registered driver whose packages are installed, else
        ``None`` (a lazy target is imported only when it can run)."""
        registration = self._drivers.get((capability, driver))
        if registration is None or any(
            not self.is_installed(name) for name in registration.requires
        ):
            return None
        return self.driver_class(capability, driver)

    def has_driver(self, capability: str, driver: str) -> bool:
        return (capability, driver) in self._drivers

    def driver_target(self, capability: str, driver: str) -> str | None:
        """The lazy ``"module:Class"`` target a driver was pre-registered with."""
        registration = self._drivers.get((capability, driver))
        return None if registration is None else registration.target

    def driver_tier(self, capability: str, driver: str) -> DriverTier | None:
        """The tier of a registered driver, read from its registration."""
        registration = self._drivers.get((capability, driver))
        return None if registration is None else registration.tier

    def driver_names_for(self, capability: str) -> list[str]:
        """Sorted registered driver names for ``capability``."""
        return sorted(d for (c, d) in self._drivers if c == capability)

    def all_driver_keys(self) -> list[str]:
        """Sorted ``"<capability>/<driver>"`` labels for all registered drivers."""
        return sorted(f"{c}/{d}" for (c, d) in self._drivers)

    def driver_tiers(self) -> dict[str, DriverTier]:
        """Sorted mapping of ``"<capability>/<driver>"`` to its tier."""
        return {
            f"{c}/{d}": registration.tier
            for (c, d), registration in sorted(self._drivers.items())
        }

    def loaded_classes(self) -> set[type[InfraProvider]]:
        """Snapshot of all provider classes loaded in this process."""
        return set(self._loaded_classes)

    def is_installed(self, name: str) -> bool:
        """Whether the top-level import ``name`` can be found, without
        importing it: ``find_spec`` reads the import path, it runs no package
        code and opens no connection. Answered once per name and registry."""
        known = self._installed.get(name)
        if known is not None:
            return known
        try:
            found = importlib.util.find_spec(name) is not None
        except (ImportError, ValueError):
            # A finder that refuses the name, or a module in sys.modules
            # without a spec: either way it cannot be imported here.
            found = False
        self._installed[name] = found
        return found

    def missing_packages_for_driver(
        self, capability: str, driver: str
    ) -> tuple[str, ...]:
        """Import names ``capability/driver`` needs that this environment lacks."""
        registration = self._drivers.get((capability, driver))
        if registration is None:
            return ()
        return tuple(n for n in registration.requires if not self.is_installed(n))

    def target_package_missing_for_driver(self, capability: str, driver: str) -> bool:
        """Whether ``capability/driver`` is a lazy target whose own package is
        not installed, so the target cannot be imported. Build-free."""
        registration = self._drivers.get((capability, driver))
        if registration is None or not registration.target:
            return False
        if registration.provider_class is not None:
            return False
        package = registration.target.partition(":")[0].split(".", 1)[0]
        return package in self.missing_packages_for_driver(capability, driver)

    def unavailable_for_driver(
        self,
        capability: str,
        name: str,
        driver: str,
        *,
        features: frozenset[str] | None = None,
    ) -> DriverUnavailableError | None:
        """A :class:`DriverUnavailableError` when ``capability/driver`` lacks
        installed packages, else ``None``. Build-free."""
        missing = self.missing_packages_for_driver(capability, driver)
        if not missing:
            return None
        registration = self._drivers[(capability, driver)]
        packages = ", ".join(repr(n) for n in missing)
        verb = "is" if len(missing) == 1 else "are"
        return DriverUnavailableError(
            f"{capability}/{name}: driver {driver!r} needs the package"
            f"{'' if len(missing) == 1 else 's'} {packages}, which {verb} not "
            "installed",
            fix=_install_fix(capability, name, registration, missing, features),
            capability=capability,
            instance=name,
            driver=driver,
            missing=missing,
            install=registration.install,
        )

    def package_absent(
        self,
        capability: str,
        name: str,
        cfg: InstanceConfig,
        features: frozenset[str] | None = None,
    ) -> DriverUnavailableError | None:
        """A :class:`DriverUnavailableError` (SANDLOOM-B037) with the install
        hint when ``cfg``'s driver is not registered and belongs to a driver
        package the kernel knows."""
        known = self._driver_packages.get((capability, cfg.driver))
        if known is None:
            return None
        package, install = known
        if (capability, cfg.driver) in self._drivers and self.is_installed(package):
            return None
        return DriverUnavailableError(
            f"{capability}/{name}: driver {cfg.driver!r} needs the package "
            f"{package!r}, which is not installed",
            fix=f"{install}, or select an installed {capability} driver"
            f"{f' that advertises {sorted(features)}' if features else ''} in "
            f"INFRA[{capability!r}][{name!r}]",
            capability=capability,
            instance=name,
            driver=cfg.driver,
            missing=(package,),
            install=install,
        )
