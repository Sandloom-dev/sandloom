"""Infrastructure registry: driver registration + config-driven resolution.

The registry is the single place that maps a ``(capability, instance name)``
to a live :class:`~sandloom.core.infra.contracts.InfraProvider`. Drivers register a
factory keyed by ``(capability, driver name)``; configuration declares which
driver backs each named instance. Providers are built lazily on first access
and cached for the lifetime of the registry.

Drivers come from two sources:

* built-in drivers (registered by :func:`register_builtin_drivers`)
* driver packages, named in the ``sandloom.drivers`` entry-point group and
  imported only when configuration selects them (:func:`load_selected_plugins`)

A business module never touches this class directly — it asks the
:class:`~sandloom.core.facade.CoreFacade` for a capability by logical name.
"""

from __future__ import annotations

import logging as logging
from importlib import metadata as metadata

from sandloom.core.config.settings import settings as settings
from sandloom.core.infra.registry.catalog import (
    DriverFactory,
    DriverRegistration,
    versions_compatible,
)
from sandloom.core.infra.registry.config_state import InstanceSnapshot
from sandloom.core.infra.registry.errors import (
    _UNAVAILABLE_CLASSES as _UNAVAILABLE_CLASSES,
)
from sandloom.core.infra.registry.errors import (
    CapabilityConflictError,
    CapabilityError,
    CapabilityUnavailable,
    ConfigSchemaError,
    DatabaseFeatureMissing,
    DevelopmentOnlyDriverRefused,
    DriverConflictError,
    DriverLoadError,
    DriverNotRegisteredError,
    DriverUnavailableError,
    ExperimentalCapabilityError,
    ExperimentalCapabilityRefused,
    ExperimentalDriverRefused,
    FeatureUnsupportedError,
    InfraRegistryError,
    InstanceNotConfiguredError,
    ProviderContractError,
    TransactionalOutboxUnsupportedError,
    UnknownCapabilityError,
)
from sandloom.core.infra.registry.errors import (
    InfraStartupError as InfraStartupError,
)
from sandloom.core.infra.registry.errors import (
    KernelOnlyCapabilityRefused as KernelOnlyCapabilityRefused,
)
from sandloom.core.infra.registry.errors import (
    UnknownDriverOptionError as UnknownDriverOptionError,
)
from sandloom.core.infra.registry.errors import (
    _install_fix as _install_fix,
)
from sandloom.core.infra.registry.errors import (
    _refuse_kernel_only as _refuse_kernel_only,
)
from sandloom.core.infra.registry.errors import (
    _refuse_removed_drivers as _refuse_removed_drivers,
)
from sandloom.core.infra.registry.errors import (
    _unavailable_class as _unavailable_class,
)
from sandloom.core.infra.registry.errors import (
    _unknown_option_error as _unknown_option_error,
)
from sandloom.core.infra.registry.lifecycle import (
    _HEALTH_TOKEN as _HEALTH_TOKEN,
)
from sandloom.core.infra.registry.lifecycle import (
    _REDACTED as _REDACTED,
)
from sandloom.core.infra.registry.lifecycle import (
    _vouched_detail as _vouched_detail,
)
from sandloom.core.infra.registry.lifecycle import (
    _vouched_health as _vouched_health,
)
from sandloom.core.infra.registry.lifecycle import (
    _vouched_mapping as _vouched_mapping,
)
from sandloom.core.infra.registry.plugins import (
    CAPABILITIES_GROUP,
    DRIVERS_GROUP,
    ConfiguredRetention,
    check_driver_class,
    configured_stream_retention,
    configured_stream_retention_seconds,
    installed_plugin_names,
    load_selected_plugins,
)
from sandloom.core.infra.registry.plugins import (
    _check_opens_after as _check_opens_after,
)
from sandloom.core.infra.registry.plugins import (
    _declared_class as _declared_class,
)
from sandloom.core.infra.registry.plugins import (
    _import_target as _import_target,
)
from sandloom.core.infra.registry.plugins import (
    _known_driver_install as _known_driver_install,
)
from sandloom.core.infra.registry.plugins import (
    _load_capability as _load_capability,
)
from sandloom.core.infra.registry.plugins import (
    _load_driver as _load_driver,
)
from sandloom.core.infra.registry.plugins import (
    _load_plugin as _load_plugin,
)
from sandloom.core.infra.registry.plugins import (
    _one_plugin as _one_plugin,
)
from sandloom.core.infra.registry.plugins import (
    _plugins as _plugins,
)
from sandloom.core.infra.registry.plugins import (
    declared_url_options as declared_url_options,
)
from sandloom.core.infra.registry.registry import InfraRegistry

logger = logging.getLogger("sandloom.core.infra")

__all__ = [
    "ConfiguredRetention",
    "configured_stream_retention",
    "configured_stream_retention_seconds",
    "versions_compatible",
    "check_driver_class",
    "InfraRegistry",
    "InstanceSnapshot",
    "InfraRegistryError",
    "CapabilityError",
    "UnknownCapabilityError",
    "CapabilityConflictError",
    "ProviderContractError",
    "DatabaseFeatureMissing",
    "FeatureUnsupportedError",
    "InstanceNotConfiguredError",
    "DriverNotRegisteredError",
    "DriverUnavailableError",
    "CapabilityUnavailable",
    "ConfigSchemaError",
    "ExperimentalCapabilityError",
    "TransactionalOutboxUnsupportedError",
    "DriverFactory",
    "DriverRegistration",
    "CAPABILITIES_GROUP",
    "DRIVERS_GROUP",
    "DriverConflictError",
    "DriverLoadError",
    "DevelopmentOnlyDriverRefused",
    "ExperimentalCapabilityRefused",
    "ExperimentalDriverRefused",
    "installed_plugin_names",
    "load_selected_plugins",
]
