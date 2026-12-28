"""Exceptions, refusal helpers, and option-error formatting for InfraRegistry."""

from __future__ import annotations

import sys
from collections.abc import Iterable
from difflib import get_close_matches
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ValidationError

from sandloom.core.config.removed_drivers import removed_driver_problem
from sandloom.core.config.settings import settings as _default_settings
from sandloom.core.infra.config import InstanceConfig
from sandloom.core.infra.ports._base import CapabilitySpec

if TYPE_CHECKING:
    from sandloom.core.infra.registry.catalog import DriverRegistration


def _current_settings() -> Any:
    """Return ``sandloom.core.infra.registry.settings`` so monkeypatches on the
    package facade apply to every collaborator without creating an import cycle."""
    pkg = sys.modules.get("sandloom.core.infra.registry")
    return (
        getattr(pkg, "settings", _default_settings)
        if pkg is not None
        else _default_settings
    )


def _install_fix(
    capability: str,
    name: str,
    registration: DriverRegistration,
    missing: tuple[str, ...],
    features: frozenset[str] | None,
) -> str:
    """The fix for a driver that cannot run here: install what it needs, or
    select another driver for the instance in ``INFRA``."""
    install = registration.install or (
        f"install {', '.join(missing)}" if missing else "reinstall the driver"
    )
    advertising = f" that advertises {sorted(features)}" if features else ""
    return (
        f"{install}, or select an installed {capability} driver{advertising} "
        f"in INFRA[{capability!r}][{name!r}]"
    )


class InfraRegistryError(RuntimeError):
    """Raised on registry misconfiguration (unknown driver/instance).

    A configuration problem found while selecting, loading or opening a
    driver. The errors a capability OPERATION raises are another hierarchy,
    :class:`sandloom.core.infra.errors.InfraError`.
    """


class InfraStartupError(InfraRegistryError):
    """One or more configured infra instances failed to open at startup.

    Raised by :meth:`InfraRegistry.aopen_all` in strict mode (production) so a
    database/cache/object-store the process cannot reach aborts the lifespan
    instead of letting the app serve traffic that will fail on first use.
    ``sandloom_code`` is SANDLOOM-B037 when an instance failed because its
    driver is not installed or cannot be imported, else unset.
    """

    def __init__(
        self, message: str, *, fix: str | None = None, code: str | None = None
    ) -> None:
        self.fix = fix
        if code is not None:
            self.sandloom_code = code
        super().__init__(message if fix is None else f"{message}\nFix: {fix}")


class CapabilityError(InfraRegistryError):
    """Base for capability-resolution problems — carries an actionable hint.

    Diagnostic by design: AI agents and operators should be able to act on the
    message without reading kernel source. Subclasses pin the exact failure;
    ``fix`` lists concrete remedies.
    """

    def __init__(self, message: str, *, fix: str | None = None) -> None:
        self.fix = fix
        # The message without the fix, for diagnostics that compose several.
        self.reason = message
        super().__init__(message if fix is None else f"{message}\nFix: {fix}")


class UnknownCapabilityError(CapabilityError):
    """No :class:`CapabilitySpec` is registered for the requested capability."""


class CapabilityConflictError(CapabilityError):
    """A capability is re-registered with a different contract/version."""


class ProviderContractError(CapabilityError):
    """A driver returned a provider that does not implement the contract."""


class FeatureUnsupportedError(CapabilityError):
    """A required feature is unknown to the spec or unsupported by the driver."""


class InstanceNotConfiguredError(CapabilityError):
    """No instance with the requested name is configured for the capability."""


class DriverNotRegisteredError(CapabilityError):
    """The instance names a driver that no plugin registered."""


class DriverUnavailableError(CapabilityError):
    """An instance's driver is registered and cannot run here (SANDLOOM-B037).

    Its packages are not installed (found build-free, by ``find_spec``), or
    building it failed to import a dependency. Carries what a diagnostic
    names: the capability, the instance, the driver, the missing import names
    and the install hint.
    """

    sandloom_code = "SANDLOOM-B037"

    def __init__(
        self,
        message: str,
        *,
        fix: str | None = None,
        capability: str = "",
        instance: str = "",
        driver: str = "",
        missing: tuple[str, ...] = (),
        install: str = "",
    ) -> None:
        self.capability = capability
        self.instance = instance
        self.driver = driver
        self.missing = missing
        self.install = install
        # The text names its code wherever it surfaces (a module's load
        # failure, a log line); ``reason`` stays untagged for composition.
        super().__init__(f"{message} [SANDLOOM-B037]", fix=fix)
        self.reason = message


class CapabilityUnavailable(CapabilityError):
    """A module requires a capability its composition cannot serve
    (SANDLOOM-B037): every unmet required requirement of the module, each
    naming the capability, instance, driver, the missing feature or package,
    and the fix. The raised class also subclasses each underlying error's
    class (:func:`_unavailable_class`)."""

    sandloom_code = "SANDLOOM-B037"

    def __init__(self, message: str, *, fix: str | None = None) -> None:
        # Not a cause's own __init__ (DriverUnavailableError's would tag twice).
        CapabilityError.__init__(self, message, fix=fix)


_UNAVAILABLE_CLASSES: dict[frozenset[type], type[CapabilityUnavailable]] = {}


def _unavailable_class(causes: tuple[type, ...]) -> type[CapabilityUnavailable]:
    """:class:`CapabilityUnavailable`, also a subclass of each cause's class
    (``FeatureUnsupportedError``, ``InstanceNotConfiguredError``, ...), so a
    handler of the precise error keeps matching the aggregated refusal. The
    code stays SANDLOOM-B037, first in the MRO."""
    distinct = {c for c in causes if not issubclass(CapabilityUnavailable, c)}
    # Keep the most derived: a base next to its subclass has no consistent MRO.
    most_derived = [
        c
        for c in distinct
        if not any(o is not c and issubclass(o, c) for o in distinct)
    ]
    bases = tuple(sorted(most_derived, key=lambda c: c.__qualname__))
    key = frozenset(bases)
    found = _UNAVAILABLE_CLASSES.get(key)
    if found is None:
        found = type(
            "CapabilityUnavailable",
            (CapabilityUnavailable, *bases),
            {"__module__": __name__, "sandloom_code": "SANDLOOM-B037"},
        )
        _UNAVAILABLE_CLASSES[key] = found
    return found


class DriverConflictError(CapabilityError):
    """A selected driver or capability name has two providers (SANDLOOM-B021)."""

    sandloom_code = "SANDLOOM-B021"


class DriverLoadError(CapabilityError):
    """A selected driver or capability cannot be used (SANDLOOM-B022)."""

    sandloom_code = "SANDLOOM-B022"


class DevelopmentOnlyDriverRefused(DriverLoadError):
    """A ``development_only`` driver selected in production (SANDLOOM-B022).

    No accepted risk lifts it: a ``memory`` driver keeps its state in one
    process, so nothing a deployment's guarantees rest on may run on it.
    """


class KernelOnlyCapabilityRefused(CapabilityError):
    """A module resolved or required a kernel-facing capability
    (``CapabilitySpec.kernel_only``: ``atomic_store``, ``lease``,
    ``broadcast``), which only the kernel reaches (SANDLOOM-B041)."""

    sandloom_code = "SANDLOOM-B041"


def _refuse_kernel_only(spec: CapabilitySpec | None, who: str = "module code") -> None:
    if spec is not None and spec.kernel_only:
        raise KernelOnlyCapabilityRefused(
            f"{who} cannot use capability {spec.name!r}: it is kernel-facing, "
            "reached only by the kernel [SANDLOOM-B041]",
            fix="use the module-facing API built on it (sandloom.sdk), or a "
            "module-facing capability; `sandloom explain SANDLOOM-B041`",
        )


class ExperimentalCapabilityRefused(CapabilityError):
    """An experimental capability configured in production (SANDLOOM-B023)."""

    sandloom_code = "SANDLOOM-B023"


class ExperimentalDriverRefused(ExperimentalCapabilityRefused):
    """An ``experimental`` driver selected in production (SANDLOOM-B023), unless
    the deployment accepts the risk ``experimental_driver`` (spec 2.5)."""


class DatabaseFeatureMissing(FeatureUnsupportedError):
    """A module uses a ``sandloom.sdk.data`` form, or declares a database
    feature, that the database instance it runs on lacks (SANDLOOM-B033)."""

    sandloom_code = "SANDLOOM-B033"


class ExperimentalCapabilityError(InstanceNotConfiguredError, DriverNotRegisteredError):
    """An EXPERIMENTAL capability was resolved but no driver is registered.

    Core ships contracts only for experimental capabilities (``document_store``,
    ``graph_store``, ``workflow``, ``search``, ``lock``, ``secrets``). Subclasses
    both :class:`InstanceNotConfiguredError` and
    :class:`DriverNotRegisteredError` so existing handlers keep matching.
    """


class ConfigSchemaError(CapabilityError):
    """An instance's options failed the capability's config schema."""


class UnknownDriverOptionError(ConfigSchemaError):
    """An instance carries an option its driver does not declare
    (SANDLOOM-B042): the accepted keys and the nearest one are named."""


def _unknown_option_error(
    capability: str,
    cfg: InstanceConfig,
    schema: type[BaseModel],
    unknown: list[str],
    exc: ValidationError,
) -> UnknownDriverOptionError:
    accepted = sorted(
        {field.alias or name for name, field in schema.model_fields.items()}
    )
    hints = []
    for key in unknown:
        near = get_close_matches(key, accepted, n=1)
        hints.append(f"{key!r} (did you mean {near[0]!r}?)" if near else repr(key))
    others = [
        f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
        for item in exc.errors()
        if item["type"] != "extra_forbidden"
    ]
    return UnknownDriverOptionError(
        f"Unknown option {', '.join(hints)} for {capability}/{cfg.name} "
        f"(driver={cfg.driver!r}); it accepts: {', '.join(accepted) or 'none'}"
        + (f". Also invalid: {'; '.join(others)}" if others else "")
        + " (sandloom explain SANDLOOM-B042)",
        fix=f"correct INFRA[{capability!r}][{cfg.name!r}]: use an accepted key "
        "or remove the unknown one",
    )


class TransactionalOutboxUnsupportedError(CapabilityError):
    """Publishing inside a UoW on a database whose driver has no outbox."""


def _refuse_removed_drivers(config: Iterable[InstanceConfig]) -> None:
    """Refuse a configuration that names a driver that was removed, from every
    way the registry takes one (the loaders refuse what they read; a
    configuration built by hand reaches the registry here)."""
    for cfg in config:
        problem = removed_driver_problem(cfg.capability, cfg.name, cfg.driver)
        if problem is not None:
            raise InfraRegistryError(problem)


def _refuse_development_only(
    cfg: InstanceConfig, registration: DriverRegistration
) -> None:
    """A ``development_only`` driver is refused in production, with no
    accepted risk to lift it (spec 2.3, SANDLOOM-B022)."""
    provider_class = registration.provider_class
    if (
        provider_class is None
        or not provider_class.development_only
        or not _current_settings().is_prod
    ):
        return
    raise DevelopmentOnlyDriverRefused(
        f"{cfg.capability}/{cfg.name}: driver {cfg.driver!r} is for development "
        "and tests only, and this is production",
        fix=f"select a production {cfg.capability} driver in "
        f"INFRA[{cfg.capability!r}][{cfg.name!r}]",
    )


def _refuse_experimental_driver(
    cfg: InstanceConfig, registration: DriverRegistration
) -> None:
    """An ``experimental`` driver is refused in production unless the risk
    ``experimental_driver`` is accepted (spec 2.5, SANDLOOM-B023). The boot
    check covers what is configured at startup; this one covers a driver
    registered or an instance configured after it. Runs after
    :func:`_refuse_development_only`, so a development-only driver always
    gets B022."""
    current = _current_settings()
    if (
        registration.tier != "experimental"
        or not current.is_prod
        or current.accepts_risk("experimental_driver")
    ):
        return
    raise ExperimentalDriverRefused(
        "Experimental drivers are configured in production: "
        f"{cfg.capability}/{cfg.name} ({cfg.driver}) "
        "(sandloom explain SANDLOOM-B023)",
        fix="select a beta or stable driver in INFRA, or accept the risk with "
        'SANDLOOM_ACCEPTED_RISKS=["experimental_driver"]',
    )


def _import_failure(
    capability: str,
    name: str,
    cfg: InstanceConfig,
    registration: DriverRegistration,
    exc: ImportError,
) -> DriverUnavailableError:
    """Building the driver failed to import a dependency: the packages it
    names were found, a transitive one was not (or is broken)."""
    missing = (exc.name.split(".", 1)[0],) if exc.name else ()
    return DriverUnavailableError(
        f"{capability}/{name}: driver {cfg.driver!r} cannot be built, an "
        f"import failed: {exc}",
        fix=_install_fix(capability, name, registration, missing, None),
        capability=capability,
        instance=name,
        driver=cfg.driver,
        missing=missing,
        install=registration.install,
    )
