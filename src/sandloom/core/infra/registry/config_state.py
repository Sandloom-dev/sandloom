"""Instance configuration state, usage tracking, and build-free validation."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic import BaseModel, ValidationError

from sandloom.core.infra.config import (
    DEFAULT_INSTANCE,
    KERNEL_INSTANCES,
    InfraConfig,
    InstanceConfig,
)
from sandloom.core.infra.ports._base import InfraProvider
from sandloom.core.infra.registry.catalog import (
    DriverCatalog,
    DriverRegistration,
    versions_compatible,
)
from sandloom.core.infra.registry.errors import (
    CapabilityError,
    ConfigSchemaError,
    DriverNotRegisteredError,
    DriverUnavailableError,
    FeatureUnsupportedError,
    InfraStartupError,
    InstanceNotConfiguredError,
    ProviderContractError,
    UnknownCapabilityError,
    _refuse_kernel_only,
    _refuse_removed_drivers,
    _unavailable_class,
    _unknown_option_error,
)

if TYPE_CHECKING:
    from sandloom.core.descriptors import CapabilityRequirement


@dataclass(frozen=True)
class InstanceSnapshot:
    """One instance's configuration + built provider (``snapshot_instance``)."""

    capability: str
    name: str
    config: InstanceConfig | None
    provider: InfraProvider | None


class ConfigState:
    """Owns ``config``, ``requested``, ``policies``, and ``strict`` state, plus
    all build-free instance inspection and validation logic."""

    def __init__(
        self,
        config: InfraConfig | None,
        *,
        strict_capabilities: bool,
        catalog: DriverCatalog,
    ) -> None:
        _refuse_removed_drivers(
            cfg for instances in (config or {}).values() for cfg in instances.values()
        )
        # capability -> {instance_name -> config}
        self.config: InfraConfig = config or {}
        # (capability, instance) a validated requirement named: with
        # KERNEL_INSTANCES and every explicit instance, what is in use.
        self.requested: set[tuple[str, str]] = set()
        # capability -> {constructor argument -> kernel policy} for the drivers
        # built from an entry point (see :meth:`set_policy`).
        self.policies: dict[str, dict[str, Callable[[], bool]]] = {}
        # When strict, a driver cannot be registered for a capability that has
        # no spec (production default via build_infra_registry). Lenient by
        # default so unit tests can build bare registries without specs.
        self.strict: bool = strict_capabilities
        self._catalog = catalog

    def set_policy(self, capability: str, **policy: Callable[[], bool]) -> None:
        """Record kernel policy hooks for ``capability``'s drivers."""
        self.policies.setdefault(capability, {}).update(policy)

    def policy_for(self, capability: str) -> Mapping[str, Callable[[], bool]]:
        """Return kernel policy hooks registered for ``capability``."""
        return self.policies.get(capability, {})

    def set_config(self, config: InfraConfig) -> None:
        """Replace the configuration after refusing removed drivers."""
        _refuse_removed_drivers(
            cfg for instances in config.values() for cfg in instances.values()
        )
        new_config: InfraConfig = {}
        for capability, instances in config.items():
            bucket = new_config.setdefault(capability, {})
            for name, cfg in instances.items():
                bucket[name] = cfg
        self.config = new_config

    def configure_instance(self, config: InstanceConfig) -> None:
        """Add/override a single named instance after refusing removed drivers."""
        _refuse_removed_drivers([config])
        self.config.setdefault(config.capability, {})[config.name] = config

    def instance_config(
        self, capability: str, name: str = DEFAULT_INSTANCE
    ) -> InstanceConfig | None:
        """The configuration of one named instance, or ``None``."""
        return self.config.get(capability, {}).get(name)

    def instances(self, capability: str) -> list[str]:
        """Return configured instance names for a capability."""
        return sorted(self.config.get(capability, {}).keys())

    def use_kernel_instance(self, capability: str, name: str) -> None:
        """Mark a configured instance as used by the kernel of this process."""
        if self.config.get(capability, {}).get(name) is not None:
            self.requested.add((capability, name))

    def in_use(self, capability: str, name: str = DEFAULT_INSTANCE) -> bool:
        """Whether something requires instance ``capability/name``."""
        if self.config.get(capability, {}).get(name) is None:
            return False
        return not self.is_unused(capability, name)

    def is_unused(self, capability: str, name: str) -> bool:
        """A configured, synthesized instance nothing requires."""
        cfg = self.config.get(capability, {}).get(name)
        return (
            cfg is not None
            and cfg.implicit
            and (capability, name) not in KERNEL_INSTANCES
            and (capability, name) not in self.requested
        )

    def missing_packages(
        self, capability: str, name: str = DEFAULT_INSTANCE
    ) -> tuple[str, ...]:
        """The import names instance ``capability/name``'s driver needs and
        this environment lacks, build-free."""
        cfg = self.config.get(capability, {}).get(name)
        if cfg is None:
            return ()
        return self._catalog.missing_packages_for_driver(capability, cfg.driver)

    def target_package_missing(self, capability: str, name: str) -> bool:
        """Whether instance ``capability/name``'s driver is a lazy target whose
        own package is not installed. Build-free."""
        cfg = self.config.get(capability, {}).get(name)
        if cfg is None:
            return False
        return self._catalog.target_package_missing_for_driver(capability, cfg.driver)

    def unavailable(
        self,
        capability: str,
        name: str,
        *,
        features: frozenset[str] | None = None,
    ) -> DriverUnavailableError | None:
        """A :class:`DriverUnavailableError` when the instance's driver lacks
        installed packages, else ``None``. Build-free."""
        cfg = self.config.get(capability, {}).get(name)
        if cfg is None:
            return None
        return self._catalog.unavailable_for_driver(
            capability, name, cfg.driver, features=features
        )

    def not_runnable(
        self, capability: str, name: str, cfg: InstanceConfig
    ) -> DriverUnavailableError | None:
        """B037 for an instance whose driver package is not installed."""
        if self.target_package_missing(capability, name):
            return self.unavailable(capability, name)
        return self._catalog.package_absent(capability, name, cfg)

    def refuse_unless_implicit(
        self,
        capability: str,
        name: str,
        cfg: InstanceConfig,
        unavailable: list[DriverUnavailableError],
    ) -> None:
        """Collect B037 for a non-implicit instance whose driver cannot run."""
        problem = None if cfg.implicit else self.unavailable(capability, name)
        if problem is not None:
            unavailable.append(problem)

    def require_instances(self, required: Iterable[tuple[str, str]]) -> None:
        """Refuse (SANDLOOM-B037) every required instance with no runnable driver."""
        problems: list[DriverUnavailableError] = []
        for capability, name in sorted(required):
            cfg = self.config.get(capability, {}).get(name)
            if cfg is None:
                problems.append(
                    DriverUnavailableError(
                        f"{capability}/{name}: no driver is selected",
                        fix=f"install a composition that selects one "
                        f"(`pip install 'sandloom[standard]'`), or name a "
                        f"driver in INFRA[{capability!r}][{name!r}], e.g. "
                        f'INFRA={{"{capability}": {{"{name}": {{"driver": '
                        '"<driver>"}}}}',
                        capability=capability,
                        instance=name,
                    )
                )
                continue
            absent = self._catalog.package_absent(capability, name, cfg)
            problem = absent or self.unavailable(capability, name)
            if problem is not None:
                problems.append(problem)
        if problems:
            first = problems[0]
            raise DriverUnavailableError(
                "The application cannot start: "
                + "; ".join(f"{p.reason} (fix: {p.fix})" for p in problems),
                fix="select a driver for each instance named and install what it "
                "needs; `sandloom explain SANDLOOM-B037`",
                capability=first.capability,
                instance=first.instance,
                driver=first.driver,
                missing=tuple(m for p in problems for m in p.missing),
                install=first.install,
            )

    def advertised_features(
        self, capability: str, name: str = DEFAULT_INSTANCE
    ) -> frozenset[str] | None:
        """The features instance ``capability/name`` advertises, build-free."""
        cfg = self.config.get(capability, {}).get(name)
        if cfg is None:
            return None
        registration = self._catalog.registration(capability, cfg.driver)
        if registration is None:
            return None
        return registration.features_for(cfg.options)

    def sql_dialects(
        self, capability: str, name: str = DEFAULT_INSTANCE
    ) -> tuple[str, frozenset[str]] | None:
        """``(driver, the SQL dialects it serves)`` for instance ``capability/name``."""
        cfg = self.config.get(capability, {}).get(name)
        if cfg is None:
            return None
        registration = self._catalog.raw_registration(capability, cfg.driver)
        if registration is None:
            return None
        return cfg.driver, registration.sql_dialects

    def open_order(self) -> list[tuple[str, str]]:
        """Every configured instance in the order ``aopen_all`` opens them."""
        pending = [(c, n) for c, instances in self.config.items() for n in instances]
        needs: dict[tuple[str, str], tuple[str, ...]] = {}
        for capability, name in pending:
            needs[(capability, name)] = ()
            if self.is_unused(capability, name):
                continue
            try:
                provider_class = self._catalog.installed_class(
                    capability, self.config[capability][name].driver
                )
            except CapabilityError:
                # A driver class refused at load (SANDLOOM-B022: it does not
                # import, a feature or a declaration is invalid). Nothing to
                # order by: opening the instance reports the same failure in
                # its place, as it always did, and the healthy ones still open
                # under a non-strict startup.
                continue
            if provider_class is not None:
                needs[(capability, name)] = provider_class.opens_after
        ordered: list[tuple[str, str]] = []
        while pending:
            waiting = {capability for capability, _ in pending}
            ready = [
                key for key in pending if not any(c in waiting for c in needs[key])
            ]
            if not ready:
                raise InfraStartupError(
                    "Infrastructure drivers wait for each other to open: "
                    + ", ".join(f"{c}/{n}" for c, n in pending),
                    fix="remove the cycle in the drivers' opens_after",
                )
            ordered.extend(ready)
            pending = [key for key in pending if key not in ready]
        return ordered

    def validate_requirement(
        self,
        capability: str,
        instance: str = DEFAULT_INSTANCE,
        *,
        features: frozenset[str] | None = None,
        version: str | None = None,
    ) -> None:
        """Validate that a requirement CAN be satisfied — without building."""
        spec = self._catalog.capability_spec(capability)
        if spec is None:
            raise UnknownCapabilityError(
                f"Capability {capability!r} is not registered",
                fix="install the package that declares it (the 'sandloom.capabilities' "
                "entry-point group) and configure it in INFRA",
            )
        _refuse_kernel_only(spec)
        if version is not None and not versions_compatible(spec.version, version):
            raise FeatureUnsupportedError(
                f"Capability {capability!r} is {spec.version}, but incompatible "
                f"version {version} was required (major versions differ)",
                fix="align the module's required version with the registered "
                "capability's MAJOR (same major is compatible)",
            )
        cfg = self.config.get(capability, {}).get(instance)
        if cfg is None:
            self._catalog.check_experimental_driver(capability)
            available = self.instances(capability) or ["<none>"]
            raise InstanceNotConfiguredError(
                f"No '{capability}' instance named {instance!r} is configured "
                f"(available: {', '.join(available)})",
                fix=f"add INFRA[{capability!r}][{instance!r}]",
            )
        absent = self._catalog.package_absent(capability, instance, cfg, features)
        if absent is not None:
            raise absent
        registration = self._catalog.raw_registration(capability, cfg.driver)
        if registration is None:
            self._catalog.check_experimental_driver(capability, cfg.driver)
            raise DriverNotRegisteredError(
                f"No driver {cfg.driver!r} registered for capability {capability!r}",
                fix="register the driver or pick a configured one",
            )
        # Before the features: advertising them loads the driver's class, and a
        # driver of a package that is not installed (a lazy install-hint row)
        # must be refused with the install hint, not a failed import.
        unavailable = self.unavailable(capability, instance, features=features)
        if unavailable is not None:
            raise unavailable
        if features:
            unknown = features - spec.features
            if unknown:
                raise FeatureUnsupportedError(
                    f"Capability {capability!r} (v{spec.version}) defines no "
                    f"feature(s) {spec.unknown_features_hint(unknown)}; known: "
                    f"{sorted(spec.features)}",
                    fix="drop the unknown feature(s) or upgrade the contract",
                )
            loaded = self._catalog.registration(capability, cfg.driver)
            advertised = (loaded or registration).features_for(cfg.options)
            missing = features - advertised
            if missing:
                raise FeatureUnsupportedError(
                    f"{capability}/{instance} driver {cfg.driver!r} declares "
                    f"{sorted(advertised)} but feature(s) "
                    f"{sorted(missing)} are required",
                    fix=f"configure {capability}/{instance} with a driver that "
                    f"supports {sorted(missing)}",
                )
        self.requested.add((capability, instance))

    def check_module_requirements(
        self, module: str, requirements: Iterable[CapabilityRequirement]
    ) -> list[tuple[CapabilityRequirement, Exception]]:
        """Validate a module's capability requirements, build-free."""
        unmet: list[tuple[str, CapabilityError]] = []
        optional: list[tuple[CapabilityRequirement, Exception]] = []
        requirements = list(requirements)
        for req in requirements:
            # Required or optional: asking for one is the refusal (B041).
            _refuse_kernel_only(
                self._catalog.capability_spec(req.capability), f"module {module!r}"
            )
        for req in requirements:
            try:
                self.validate_requirement(
                    req.capability,
                    req.instance,
                    features=req.features or None,
                    version=req.version,
                )
            except CapabilityError as exc:
                if req.required:
                    unmet.append((self.describe_unmet(req, exc), exc))
                else:
                    optional.append((req, exc))
            except Exception as exc:
                if req.required:
                    raise
                optional.append((req, exc))
        if unmet:
            error = _unavailable_class(tuple(type(exc) for _text, exc in unmet))
            raise error(
                f"module {module!r} requires infrastructure this composition "
                f"cannot serve [SANDLOOM-B037]: {'; '.join(t for t, _e in unmet)}",
                fix="install or select what each requirement names; "
                "`sandloom explain SANDLOOM-B037`",
            )
        return optional

    def describe_unmet(self, req: CapabilityRequirement, exc: CapabilityError) -> str:
        cfg = self.config.get(req.capability, {}).get(req.instance)
        where = [f"instance {req.instance!r}"]
        if cfg is not None:
            where.append(f"driver {cfg.driver!r}")
        if req.features:
            where.append(f"features {sorted(req.features)}")
        fix = f"; fix: {exc.fix}" if exc.fix else ""
        return f"capability {req.capability!r} ({', '.join(where)}): {exc.reason}{fix}"

    def check_contract(
        self, capability: str, name: str, provider: InfraProvider
    ) -> None:
        spec = self._catalog.capability_spec(capability)
        if spec is None:
            return  # lenient registry: no spec registered → no contract check
        if not isinstance(provider, spec.provider_contract):
            raise ProviderContractError(
                f"Driver for {capability}/{name} returned "
                f"{type(provider).__name__}, which does not implement the "
                f"{spec.provider_contract.__name__} contract for capability "
                f"{capability!r}",
                fix="fix the driver to subclass the capability's provider contract",
            )

    @staticmethod
    def check_declared_features(
        name: str,
        cfg: InstanceConfig,
        registration: DriverRegistration,
        provider: InfraProvider,
    ) -> None:
        """The preflight reads the declaration, a request reads the instance: they
        must agree, or a requirement passes at startup and fails on first use."""
        declared = registration.features_for(cfg.options)
        actual = provider.features()
        if declared != actual:
            raise ProviderContractError(
                f"Driver {cfg.capability}/{cfg.driver} declares features "
                f"{sorted(declared)} but instance {name!r} reports {sorted(actual)}",
                fix="declare features once, in supported_features (or features_for "
                "when they depend on an option), and do not override features()",
            )

    def check_features(
        self,
        capability: str,
        name: str,
        provider: InfraProvider,
        required: frozenset[str],
    ) -> None:
        spec = self._catalog.capability_spec(capability)
        if spec is not None:
            unknown = required - spec.features
            if unknown:
                raise FeatureUnsupportedError(
                    f"Capability {capability!r} (v{spec.version}) defines no "
                    f"feature(s) {spec.unknown_features_hint(unknown)}; known: "
                    f"{sorted(spec.features)}",
                    fix="drop the unknown feature(s) or upgrade the capability "
                    "contract",
                )
        supported = provider.features()
        missing = required - supported
        if missing:
            raise FeatureUnsupportedError(
                f"{capability}/{name} driver {provider.driver!r} supports "
                f"{sorted(supported)} but feature(s) {sorted(missing)} are "
                "required",
                fix=f"configure {capability}/{name} with a driver that supports "
                f"{sorted(missing)}",
            )

    def validate_options(
        self, capability: str, cfg: InstanceConfig, registration: DriverRegistration
    ) -> None:
        # Driver-level schema wins (drivers of one capability take different
        # config); the capability schema covers only common fields.
        spec = self._catalog.capability_spec(capability)
        schema = registration.config_schema or (
            spec.config_schema if spec is not None else None
        )
        if schema is None:
            return
        try:
            schema(**cfg.options)
        except ValidationError as exc:
            unknown = [
                str(item["loc"][0])
                for item in exc.errors()
                if item["type"] == "extra_forbidden" and item["loc"]
            ]
            if unknown and isinstance(schema, type) and issubclass(schema, BaseModel):
                raise _unknown_option_error(
                    capability, cfg, schema, unknown, exc
                ) from exc
            raise ConfigSchemaError(
                f"Invalid options for {capability}/{cfg.name} "
                f"(driver={cfg.driver!r}): {exc}",
                fix=f"correct INFRA[{capability!r}][{cfg.name!r}] to match the "
                f"{schema.__name__} schema",
            ) from exc
        except Exception as exc:  # normalize to a diagnostic
            raise ConfigSchemaError(
                f"Invalid options for {capability}/{cfg.name} "
                f"(driver={cfg.driver!r}): {exc}",
                fix=f"correct INFRA[{capability!r}][{cfg.name!r}] to match the "
                f"{schema.__name__} schema",
            ) from exc

    def validate(
        self,
        *,
        refuse_development_only: Callable[[InstanceConfig, DriverRegistration], None],
    ) -> None:
        """Fail fast at startup on any unbuildable infrastructure instance."""
        missing: list[str] = []
        unavailable: list[DriverUnavailableError] = []
        for capability, instances in self.config.items():
            for name, cfg in instances.items():
                self.validate_instance(
                    capability,
                    name,
                    cfg,
                    missing,
                    unavailable,
                    refuse_development_only=refuse_development_only,
                )
        if unavailable:
            first = unavailable[0]
            raise DriverUnavailableError(
                "An instance selected in INFRA has a driver that cannot run here: "
                + "; ".join(f"{u.reason} (fix: {u.fix})" for u in unavailable),
                fix="install what the driver needs, or select an installed "
                "driver in INFRA; `sandloom explain SANDLOOM-B037`",
                capability=first.capability,
                instance=first.instance,
                driver=first.driver,
                missing=tuple(n for u in unavailable for n in u.missing),
                install=first.install,
            )
        if missing:
            raise DriverNotRegisteredError(
                "Configured infrastructure instances have no registered driver: "
                + ", ".join(sorted(missing)),
                fix="install the driver package (an entry point "
                "'<capability>.<driver>' in the 'sandloom.drivers' group) or pick "
                "a known driver in INFRA",
            )

    def validate_instance(
        self,
        capability: str,
        name: str,
        cfg: InstanceConfig,
        missing: list[str],
        unavailable: list[DriverUnavailableError],
        *,
        refuse_development_only: Callable[[InstanceConfig, DriverRegistration], None],
    ) -> None:
        """One instance's build-free checks for :meth:`validate`."""
        if self.target_package_missing(capability, name):
            self.refuse_unless_implicit(capability, name, cfg, unavailable)
            return
        registration = self._catalog.registration(capability, cfg.driver)
        if registration is None:
            absent = self._catalog.package_absent(capability, name, cfg)
            if absent is None:
                missing.append(f"{capability}/{name} (driver={cfg.driver!r})")
            elif not cfg.implicit:
                unavailable.append(absent)
            return
        # Build-free: instantiates the config schema only — never the
        # provider. Raises ConfigSchemaError with an actionable fix.
        if not cfg.implicit:
            refuse_development_only(cfg, registration)
        self.validate_options(capability, cfg, registration)
        if not cfg.implicit:
            problem = self.unavailable(capability, name)
            if problem is not None:
                unavailable.append(problem)
