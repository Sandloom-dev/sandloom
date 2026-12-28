"""Entry-point plugin loading, driver-class checks, and retention reads."""

from __future__ import annotations

import importlib
import inspect
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from importlib import metadata
from typing import TYPE_CHECKING, Any, cast

from pydantic import BaseModel

from sandloom.core.infra.config import (
    DEFAULT_INSTANCE,
    InfraConfig,
    InstanceConfig,
    resolved_eventbus,
)
from sandloom.core.infra.ports._base import (
    DRIVER_TIERS,
    CapabilitySpec,
    InfraProvider,
)
from sandloom.core.infra.registry.errors import (
    DriverConflictError,
    DriverLoadError,
    FeatureUnsupportedError,
)

if TYPE_CHECKING:
    from sandloom.core.infra.registry.catalog import DriverRegistration
    from sandloom.core.infra.registry.registry import InfraRegistry

#: Entry-point groups: ``"<capability>.<driver>" = "pkg.driver:Class"`` and
#: ``"<capability>" = "pkg.contracts:SPEC"``.
DRIVERS_GROUP = "sandloom.drivers"
CAPABILITIES_GROUP = "sandloom.capabilities"


def _seam(name: str, fallback: Any) -> Any:
    """Resolve test-patched attributes from ``sandloom.core.infra.registry``
    without importing the package (keeps the sibling graph acyclic)."""
    pkg = sys.modules.get("sandloom.core.infra.registry")
    return getattr(pkg, name, fallback) if pkg is not None else fallback


def _plugins(group: str, name: str) -> list[metadata.EntryPoint]:
    return list(metadata.entry_points().select(group=group, name=name))


def _load_plugin(entry: metadata.EntryPoint, what: str) -> Any:
    try:
        return entry.load()
    except Exception as exc:
        raise DriverLoadError(
            f"{what} ({entry.value}) failed to import: {exc!r}",
            fix="fix or reinstall the package that publishes it, or select another "
            "one in INFRA",
        ) from exc


def _one_plugin(group: str, name: str) -> metadata.EntryPoint | None:
    found = _plugins(group, name)
    if len(found) > 1:
        owners = sorted(e.dist.name if e.dist else e.value for e in found)
        raise DriverConflictError(
            f"{name!r} in the {group!r} entry-point group has several providers: "
            f"{', '.join(owners)}",
            fix="uninstall all but one of these packages",
        )
    return found[0] if found else None


def _load_capability(registry: InfraRegistry, capability: str) -> None:
    entry = _seam("_one_plugin", _one_plugin)(CAPABILITIES_GROUP, capability)
    if entry is None:
        return
    if registry.capability_spec(capability) is not None:
        raise DriverConflictError(
            f"Capability {capability!r} is built in, and {entry.value} declares it too",
            fix="rename the capability in that package",
        )
    spec = _load_plugin(entry, f"Capability {capability!r}")
    if not isinstance(spec, CapabilitySpec) or spec.name != capability:
        raise DriverLoadError(
            f"{entry.value} is not the CapabilitySpec of {capability!r}",
            fix="point the entry point at a CapabilitySpec with this name",
        )
    registry.register_capability(spec)


def _load_driver(registry: InfraRegistry, cfg: InstanceConfig) -> None:
    key = f"{cfg.capability}.{cfg.driver}"
    entry = _seam("_one_plugin", _one_plugin)(DRIVERS_GROUP, key)
    if entry is None:
        return
    if registry.has_driver(cfg.capability, cfg.driver):
        if registry.driver_target(cfg.capability, cfg.driver) == entry.value:
            # The kernel's pre-registered row names this very entry point (a
            # driver package it knows): one driver, registered lazily already.
            return
        raise DriverConflictError(
            f"Driver {key!r} is built in, and {entry.value} publishes it too",
            fix="rename the driver in that package: another behaviour is another "
            "driver name, selected in INFRA",
        )
    driver = _load_plugin(entry, f"Driver {key!r}")
    provider_class = check_driver_class(
        key, driver, registry.capability_spec(cfg.capability)
    )
    registry.register_driver(
        cfg.capability,
        cfg.driver,
        provider_class,
        requires=provider_class.required_imports,
        install=provider_class.install_hint,
        tier=provider_class.tier,
    )


def check_driver_class(
    key: str, driver: object, spec: CapabilitySpec | None
) -> type[InfraProvider]:
    """``driver`` as a provider class, checked as every driver is, built-ins
    included (SANDLOOM-B022): a subclass of the capability's contract that
    implements every abstract method, states the integer ``contract_version``
    of the capability's major, declares only the spec's features and valid
    dependency metadata."""
    contract = spec.provider_contract if spec else InfraProvider
    if not (isinstance(driver, type) and issubclass(driver, contract)):
        raise DriverLoadError(
            f"Driver {key!r} ({driver!r}) is not a subclass of {contract.__name__}",
            fix=f"point the entry point at a {contract.__name__} subclass",
        )
    missing = sorted(
        name
        for name in inspect.getattr_static(contract, "__abstractmethods__", ())
        if not callable(getattr(driver, name, None))
        or name in getattr(driver, "__abstractmethods__", ())
    )
    if missing:
        raise DriverLoadError(
            f"Driver {key!r} does not implement {', '.join(missing)}",
            fix="implement every abstract method of the contract",
        )
    major = spec.major if spec is not None else None
    if spec is not None and major is None:
        raise DriverLoadError(
            f"Driver {key!r} cannot load: capability {spec.name!r} has no integer "
            f"major (version {spec.version!r}, no major stated), so no "
            "contract_version can be checked against it",
            fix="give the CapabilitySpec a version such as 'v1' or an explicit major",
        )
    written_for = getattr(driver, "contract_version", None)
    example = major if major is not None else 1
    if written_for is None:
        raise DriverLoadError(
            f"Driver {key!r} declares no contract_version",
            fix=f"add a class attribute, for example contract_version = {example}",
        )
    if not isinstance(written_for, int) or isinstance(written_for, bool):
        raise DriverLoadError(
            f"Driver {key!r} declares contract_version {written_for!r}: it is the "
            "integer major of the capability contract (a string such as 'v1' is "
            "a driver written before contract majors were integers)",
            fix=f"install a version of the driver written for contract_version = "
            f"{example}",
        )
    if spec is not None and major is not None and written_for != major:
        raise DriverLoadError(
            f"Driver {key!r} was written for contract_version {written_for}, and "
            f"the capability {spec.name!r} is {major}",
            fix="install a version of the driver for this contract",
        )
    provider_class = cast("type[InfraProvider]", driver)
    required_imports = provider_class.required_imports
    install_hint = provider_class.install_hint
    if (
        not isinstance(required_imports, tuple)
        or any(
            not isinstance(name, str) or not name.isidentifier()
            for name in required_imports
        )
        or not isinstance(install_hint, str)
        or not isinstance(provider_class.development_only, bool)
        or provider_class.tier not in DRIVER_TIERS
    ):
        raise DriverLoadError(
            f"Driver {key!r} declares invalid dependency metadata",
            fix="set required_imports to a tuple of top-level import names, "
            "install_hint to a string, development_only to a bool and tier to one "
            f"of {', '.join(DRIVER_TIERS)}",
        )
    _check_opens_after(key, provider_class)
    if spec is not None:
        unknown = frozenset(provider_class.supported_features) - spec.features
        if unknown:
            raise FeatureUnsupportedError(
                f"Driver {key!r} declares feature(s) "
                f"{spec.unknown_features_hint(unknown)} not defined by capability "
                f"{spec.name!r} (known: {sorted(spec.features)})",
                fix="add the feature to the CapabilitySpec or drop it",
            )
    return provider_class


def _check_opens_after(key: str, provider_class: type[InfraProvider]) -> None:
    """``opens_after`` is a tuple of capability names other than the driver's
    own (SANDLOOM-B022): a bare string iterates by character and would order
    nothing, silently, and a capability waiting for itself would be dropped."""
    opens_after = provider_class.opens_after
    if not isinstance(opens_after, tuple) or any(
        not isinstance(name, str) or not name.isidentifier() for name in opens_after
    ):
        raise DriverLoadError(
            f"Driver {key!r} declares opens_after {opens_after!r}: it is a tuple "
            "of capability names",
            fix='set opens_after to a tuple such as ("cache",), never a bare string',
        )
    if key.partition(".")[0] in opens_after:
        raise DriverLoadError(
            f"Driver {key!r} declares opens_after {opens_after!r}, which names its "
            "own capability: instances of one capability open in INFRA's order",
            fix="name the other capabilities this driver reads state from",
        )


def _import_target(
    capability: str, driver: str, registration: DriverRegistration
) -> object:
    """Import a pre-registered ``"module:Class"`` target (SANDLOOM-B022 when
    it cannot be: a slice not delivered yet names itself)."""
    target = registration.target or ""
    module_name, _, attribute = target.partition(":")
    key = f"{capability}.{driver}"
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        if exc.name == module_name and registration.delivered_by:
            raise DriverLoadError(
                f"Driver {key!r} is pre-registered for {registration.delivered_by}, "
                f"which delivers {module_name}; this build does not have it yet",
                fix=f"select another {capability} driver in INFRA[{capability!r}] "
                f"until {registration.delivered_by} lands",
            ) from exc
        raise DriverLoadError(
            f"Driver {key!r} ({target}) failed to import: {exc!r}",
            fix="fix the installation, or select another driver in INFRA",
        ) from exc
    except Exception as exc:
        raise DriverLoadError(
            f"Driver {key!r} ({target}) failed to import: {exc!r}",
            fix="fix the installation, or select another driver in INFRA",
        ) from exc
    found = getattr(module, attribute, None)
    if found is None and registration.delivered_by:
        raise DriverLoadError(
            f"Driver {key!r} is pre-registered for {registration.delivered_by}, "
            f"which delivers {target}; this build does not have it yet",
            fix=f"select another {capability} driver in INFRA[{capability!r}] "
            f"until {registration.delivered_by} lands",
        )
    return found


def load_selected_plugins(registry: InfraRegistry, config: InfraConfig) -> None:
    """Import only the driver packages ``config`` selects, by name.

    No order to depend on, and an unselected package runs no code. A selected
    name with two providers, or one that cannot be used, stops startup: it could
    not serve anyway, and the operator sees the cause.
    """
    for capability, instances in config.items():
        _load_capability(registry, capability)
        # One driver can back several instances: load each name once.
        for driver in {cfg.driver: cfg for cfg in instances.values()}.values():
            _load_driver(registry, driver)


def installed_plugin_names() -> list[str]:
    """Every driver name installed, read from metadata without importing it."""
    return sorted(e.name for e in metadata.entry_points().select(group=DRIVERS_GROUP))


def _declared_class(capability: str, driver: str) -> type[InfraProvider] | None:
    """The provider class an installed package publishes for ``capability`` /
    ``driver`` through its entry point, without a registry: for the readers of a
    configuration that run in a process which builds none. ``None`` when no
    package publishes it (a driver of the kernel itself included); a package
    that cannot be imported, or publishes it twice, raises as the registry does."""
    key = f"{capability}.{driver}"
    entry = _seam("_one_plugin", _one_plugin)(DRIVERS_GROUP, key)
    if entry is None:
        return None
    return check_driver_class(key, _load_plugin(entry, f"Driver {key!r}"), None)


def declared_url_options(
    selection: Mapping[str, Mapping[str, Mapping[str, object]]],
) -> dict[str, str]:
    """``{"<capability>.<driver>": url option}`` for every driver ``selection``
    (``{capability: {instance: {"driver": ...}}}``) names whose installed package
    declares one (``InfraProvider.url_option``): which instances connect to a
    server by url, read from the drivers and never from a table of the kernel.
    A driver with no package (a kernel driver, or one not installed) and one that
    declares none are left out; a package that fails to load raises as the
    registry does."""
    declared_class = _seam("_declared_class", _declared_class)
    found: dict[str, str] = {}
    for capability, instances in selection.items():
        for name, spec in instances.items():
            if not isinstance(spec, Mapping):
                raise TypeError(
                    f"the selection of {capability}.{name} must be a mapping of "
                    f"options, not {type(spec).__name__}"
                )
            driver = spec.get("driver")
            key = f"{capability}.{driver}"
            if not isinstance(driver, str) or key in found:
                continue
            provider_class = declared_class(capability, driver)
            if provider_class is not None and provider_class.url_option is not None:
                found[key] = provider_class.url_option
    return found


@dataclass(frozen=True, slots=True)
class ConfiguredRetention:
    """What :func:`configured_stream_retention` found: ``seconds`` (``0``:
    never trimmed by age), or ``None`` with the ``reason`` it cannot be
    determined, worded for the operator (it names what to install or change)."""

    seconds: int | None
    reason: str | None = None


def _known_driver_install(capability: str, driver: str) -> str | None:
    """The install command of a driver of a package the kernel knows by name
    (``KNOWN_DRIVER_PACKAGES``), ``None`` for any other driver. Reached by name:
    the bootstrap sits above the infra layer (ADR-0007), and only the failure
    path of a configuration read needs it."""
    bootstrap = importlib.import_module("sandloom.core.drivers.bootstrap")
    known = bootstrap.KNOWN_DRIVER_PACKAGES.get((capability, driver))
    return None if known is None else str(known[1])


def configured_stream_retention(
    settings: Any, instance: str = DEFAULT_INSTANCE
) -> ConfiguredRetention:
    """The age bound the eventbus ``instance`` is CONFIGURED with
    (``seconds``; ``0``: entries are never trimmed by age): its
    ``retention_seconds`` option, else the default its driver's
    ``options_schema`` gives that option (a ``streams`` bus that leaves it out
    has seven days).

    A pure configuration read: no bus is built and no process's live bus is
    asked, so a tool running in another process (a CLI with a volatile bus of
    its own) learns the retention of the deployment's bus. ``seconds`` is
    ``None``, with the ``reason``, when it cannot be determined: the instance
    is not configured; it states an invalid value; its driver's package is not
    installed in this process (the reason names the package to install) or is
    installed but fails to load; or the driver has no ``retention_seconds``
    option with a default (a volatile ``memory`` / ``broadcast`` bus keeps no
    stream). A driver package that is missing or fails to load never raises
    from here (a read-only probe, ``check``, ``doctor`` or purge, must still say
    why); a malformed ``INFRA`` still raises ``InfraConfigError``, which
    :func:`resolved_eventbus` refuses with its own message.
    """
    found = resolved_eventbus(settings).get(instance)
    if found is None:
        return ConfiguredRetention(
            None, f"no eventbus instance {instance!r} is configured"
        )
    value = found.options.get("retention_seconds")
    if value is None:
        driver = found.driver
        declared_class = _seam("_declared_class", _declared_class)
        try:
            provider_class = declared_class("eventbus", driver)
        except (DriverLoadError, DriverConflictError) as exc:
            return ConfiguredRetention(
                None,
                f"the {driver!r} event bus driver is installed but cannot be "
                f"loaded ({exc}): fix the installation",
            )
        if provider_class is None:
            install = _known_driver_install("eventbus", driver)
            if install is not None:
                return ConfiguredRetention(
                    None,
                    f"the {driver!r} event bus is configured but its driver "
                    f"package is not installed in this process ({install}): "
                    "install it where this command runs",
                )
        schema = provider_class.options_schema if provider_class else None
        if isinstance(schema, type) and issubclass(schema, BaseModel):
            declared = schema.model_fields.get("retention_seconds")
            value = None if declared is None else declared.get_default()
        if value is None or not isinstance(value, int):
            return ConfiguredRetention(
                None,
                f"the {driver!r} event bus has no retention_seconds option with "
                "a default (a volatile bus keeps no stream): select the streams "
                "bus (EVENT_BUS_BACKEND=streams) and set "
                "INFRA.eventbus.default.retention_seconds",
            )
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return ConfiguredRetention(
            None,
            f"retention_seconds of eventbus {instance!r} is {value!r}: it must "
            "be a non-negative integer",
        )
    return ConfiguredRetention(value)


def configured_stream_retention_seconds(
    settings: Any, instance: str = DEFAULT_INSTANCE
) -> int | None:
    """:func:`configured_stream_retention`'s ``seconds``: ``None`` when the
    retention cannot be determined (it does not say why)."""
    return configured_stream_retention(settings, instance).seconds
