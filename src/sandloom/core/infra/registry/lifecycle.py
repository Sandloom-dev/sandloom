"""Provider instance cache, resolution, health probing, and lifecycle."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import re
import threading
from collections.abc import Callable, Mapping
from typing import Any

from sandloom.core.descriptors import HealthResult
from sandloom.core.infra.config import DEFAULT_INSTANCE, InstanceConfig
from sandloom.core.infra.ports._base import InfraProvider, health_failure_details
from sandloom.core.infra.registry.catalog import (
    DriverCatalog,
    DriverRegistration,
    versions_compatible,
)
from sandloom.core.infra.registry.config_state import ConfigState, InstanceSnapshot
from sandloom.core.infra.registry.errors import (
    DriverLoadError,
    DriverNotRegisteredError,
    DriverUnavailableError,
    FeatureUnsupportedError,
    InfraStartupError,
    InstanceNotConfiguredError,
    ProviderContractError,
    _current_settings,
    _import_failure,
    _refuse_experimental_driver,
    _refuse_kernel_only,
)

logger = logging.getLogger("sandloom.core.infra")

#: A health detail string the registry passes on: one token (an error type
#: name, a driver name, ``no-pong``, ``<driver>:<run_id>``). Anything else is
#: free text that may carry a URL, a host with credentials or a key.
_HEALTH_TOKEN = re.compile(r"[A-Za-z0-9_.:\-]{1,64}")
_REDACTED = "<redacted>"


def _vouched_detail(value: object) -> object:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if _HEALTH_TOKEN.fullmatch(value) else _REDACTED
    if isinstance(value, Mapping):
        return _vouched_mapping(value)
    if isinstance(value, (list, tuple)):
        return [_vouched_detail(v) for v in value]
    return _REDACTED


def _vouched_mapping(value: Mapping[Any, Any]) -> dict[str, object]:
    """A details mapping whose keys pass as its values do: an entry whose key
    is not one token (a URL, a host with credentials) becomes
    ``"<redacted>": "<redacted>"``, its value unread."""
    vouched: dict[str, object] = {}
    for key, item in value.items():
        if isinstance(key, str) and _HEALTH_TOKEN.fullmatch(key):
            vouched[key] = _vouched_detail(item)
        else:
            vouched[_REDACTED] = _REDACTED
    return vouched


def _vouched_health(result: HealthResult) -> HealthResult:
    """A driver's health result with only what the registry can vouch for in
    its ``details`` (spec 2.4): numbers, booleans and single-token strings
    pass, under single-token keys; any other value becomes ``"<redacted>"``,
    any other key's entry ``"<redacted>": "<redacted>"``."""
    if not result.details:
        return result
    return dataclasses.replace(result, details=_vouched_mapping(result.details))


class ProviderLifecycle:
    """Owns built providers, retired providers, the build lock, and all
    open/close/health/snapshot operations."""

    def __init__(
        self,
        *,
        catalog: DriverCatalog,
        config_state: ConfigState,
        refuse_development_only: Callable[[InstanceConfig, DriverRegistration], None],
        provider_lookup: Callable[[str, str], InfraProvider] | None = None,
    ) -> None:
        self._catalog = catalog
        self._config_state = config_state
        self._refuse_development_only = refuse_development_only
        self._provider_lookup = provider_lookup
        # (capability, instance_name) -> built provider (lazy cache)
        self.providers: dict[tuple[str, str], InfraProvider] = {}
        self.retired_providers: list[InfraProvider] = []
        # Guards the check-then-build in provider() so two threads (sync test
        # clients, thread-pool callers) cannot each build a provider and leak
        # the loser's engine/pool (it would never be in providers, so
        # aclose_all would miss it).
        self.build_lock = threading.Lock()

    def retire_all(self) -> None:
        self.retired_providers.extend(self.providers.values())
        self.providers.clear()

    def retire_one(self, key: tuple[str, str]) -> None:
        retired = self.providers.pop(key, None)
        if retired is not None:
            self.retired_providers.append(retired)

    def snapshot_instance(
        self, capability: str, name: str = DEFAULT_INSTANCE
    ) -> InstanceSnapshot:
        """Capture one instance's configuration AND built provider (if any)."""
        return InstanceSnapshot(
            capability=capability,
            name=name,
            config=self._config_state.instance_config(capability, name),
            provider=self.providers.get((capability, name)),
        )

    def restore_instance(self, snapshot: InstanceSnapshot) -> InfraProvider | None:
        """Put back a :meth:`snapshot_instance`; returns the provider it displaced."""
        key = (snapshot.capability, snapshot.name)
        displaced = self.providers.pop(key, None)
        if snapshot.config is not None:
            self._config_state.config.setdefault(snapshot.capability, {})[
                snapshot.name
            ] = snapshot.config
        else:
            self._config_state.config.get(snapshot.capability, {}).pop(
                snapshot.name, None
            )
        if snapshot.provider is not None:
            self.providers[key] = snapshot.provider
        return None if displaced is snapshot.provider else displaced

    def all_built(self) -> list[InfraProvider]:
        """Return providers that have actually been instantiated."""
        return list(self.providers.values())

    def provider(self, capability: str, name: str = DEFAULT_INSTANCE) -> InfraProvider:
        """Return (building+caching on first use) a provider instance."""
        cache_key = (capability, name)
        cached = self.providers.get(cache_key)
        if cached is not None:
            return cached

        with self.build_lock:
            # Re-check under the lock: another thread may have built it while we
            # waited.
            cached = self.providers.get(cache_key)
            if cached is not None:
                return cached

            instance_cfg = self._config_state.config.get(capability, {}).get(name)
            if instance_cfg is None:
                self._catalog.check_experimental_driver(capability)
                available = self._config_state.instances(capability) or ["<none>"]
                raise InstanceNotConfiguredError(
                    f"No '{capability}' instance named {name!r} is configured "
                    f"(available: {', '.join(available)})",
                    fix=f"add INFRA[{capability!r}][{name!r}] or request a "
                    "configured instance",
                )
            problem = self._config_state.not_runnable(capability, name, instance_cfg)
            if problem is not None:
                # A driver whose package is not installed: B037 with the
                # install hint, before a target is imported (which would only
                # fail with a generic load error).
                raise problem
            registration = self._catalog.registration(capability, instance_cfg.driver)
            if registration is None:
                self._catalog.check_experimental_driver(capability, instance_cfg.driver)
                known = self._catalog.driver_names_for(capability)
                raise DriverNotRegisteredError(
                    f"No driver {instance_cfg.driver!r} registered for capability "
                    f"'{capability}' (known: {', '.join(known) or '<none>'})",
                    fix="install a driver package (an entry point "
                    f"'{capability}.{instance_cfg.driver}' in the 'sandloom.drivers' "
                    "group) or pick a known driver",
                )
            self._refuse_development_only(instance_cfg, registration)
            _refuse_experimental_driver(instance_cfg, registration)
            self._config_state.validate_options(capability, instance_cfg, registration)
            factory = registration.factory
            if factory is None:  # pragma: no cover - every row ends with one
                raise DriverLoadError(
                    f"Driver {capability}/{instance_cfg.driver} has no factory",
                    fix="register the driver with its provider class",
                )
            try:
                provider = factory(instance_cfg)
            except ImportError as exc:
                raise _import_failure(
                    capability, name, instance_cfg, registration, exc
                ) from exc
            # "Kernel-synthesized" is a development fact only: in production a
            # synthesized instance (the beat lease, the streams bus, both on the
            # composition's default driver) that shares the default cache's
            # server is as real a risk as a declared one, so its drivers word
            # the shared-endpoint message as a WARNING there.
            provider.implicit = (
                instance_cfg.implicit and not _current_settings().is_prod
            )
            self._config_state.check_contract(capability, name, provider)
            if self._config_state.strict:
                self._config_state.check_declared_features(
                    name, instance_cfg, registration, provider
                )
            self.providers[cache_key] = provider
            logger.debug(
                "[infra] built %s/%s via driver %s",
                capability,
                name,
                instance_cfg.driver,
            )
            return provider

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
        spec = self._catalog.capability_spec(capability)
        _refuse_kernel_only(spec)
        if (
            version is not None
            and spec is not None
            and not versions_compatible(spec.version, version)
        ):
            raise FeatureUnsupportedError(
                f"Capability {capability!r} is {spec.version}, but this code was "
                f"written for {version}",
                fix="align the CapabilityRef with the capability's major version",
            )
        provider = (self._provider_lookup or self.provider)(capability, name)
        if contract is not None and not isinstance(provider, contract):
            raise ProviderContractError(
                f"{capability}/{name} provider {type(provider).__name__} does "
                f"not implement {contract.__name__}",
                fix="use a driver whose provider implements the requested contract",
            )
        if features:
            self._config_state.check_features(capability, name, provider, features)
        return provider

    async def health_all(
        self, *, skip: frozenset[str] = frozenset()
    ) -> dict[str, HealthResult]:
        """Health-probe every instance in use (builds them as needed)."""
        await self.close_retired()

        async def probe(capability: str, name: str) -> tuple[str, HealthResult]:
            try:
                provider = (self._provider_lookup or self.provider)(capability, name)
                result = await asyncio.wait_for(
                    provider.health(),
                    timeout=_current_settings().health_check_timeout_seconds,
                )
                result = _vouched_health(result)
            except Exception as exc:  # noqa: BLE001 - any failure is a failed probe
                # The type only: an exception text can carry a URL with
                # credentials or a key (spec 2.4, health redaction).
                result = HealthResult(
                    status="fail", details=health_failure_details(exc)
                )
            return f"{capability}:{name}", result

        return dict(
            await asyncio.gather(
                *(
                    probe(capability, name)
                    for capability, instances in self._config_state.config.items()
                    if capability not in skip
                    for name in instances
                    if not self._config_state.is_unused(capability, name)
                )
            )
        )

    async def aopen_all(self, *, strict: bool = False) -> None:
        """Eagerly build and ``aopen()`` every configured instance."""
        failures: list[str] = []
        unavailable = False
        await self.close_retired()
        for capability, name in self._config_state.open_order():
            if self._config_state.is_unused(capability, name):
                logger.debug(
                    "[infra] %s/%s is a synthesized default nothing requires: "
                    "not opened",
                    capability,
                    name,
                )
                continue
            failure = await self.open_one(capability, name, strict=strict)
            if failure is not None:
                failures.append(failure[0])
                unavailable = unavailable or failure[1]
        if failures:
            raise InfraStartupError(
                "Infrastructure failed to open at startup: " + "; ".join(failures),
                fix=(
                    "install what each SANDLOOM-B037 instance names; "
                    if unavailable
                    else ""
                )
                + "check the DSN/credentials/reachability of the failing "
                "instance(s); the process will not serve traffic until every "
                "configured instance opens (strict startup is on in production)",
                code="SANDLOOM-B037" if unavailable else None,
            )

    async def open_one(
        self, capability: str, name: str, *, strict: bool
    ) -> tuple[str, bool] | None:
        """Build and open one instance for :meth:`aopen_all`."""
        try:
            problem = self._config_state.unavailable(capability, name)
            if problem is not None:
                raise problem
            provider = (self._provider_lookup or self.provider)(capability, name)
            await provider.aopen()
        except DriverUnavailableError as exc:
            # An installation fact, not reachability: the message says what
            # to install, a traceback adds nothing.
            if not strict:
                logger.warning("[infra] %s", exc)
                return None
            logger.error("[infra] %s", exc)
            return f"{exc.reason} [SANDLOOM-B037] ({exc.fix})", True
        except Exception as exc:
            # A security misconfiguration (e.g. an application role that could
            # escape tenant RLS) aborts startup in every environment, not only
            # under strict (production) startup.
            if not (strict or getattr(exc, "fatal_at_startup", False)):
                logger.warning(
                    "[infra] error opening %s/%s", capability, name, exc_info=True
                )
                return None
            logger.error(
                "[infra] failed to open %s/%s", capability, name, exc_info=True
            )
            return f"{capability}/{name}: {exc}", False
        return None

    async def aclose_all(self) -> None:
        """Close every built provider (best-effort, never raises)."""
        providers = list(self.providers.values())
        self.providers.clear()
        self.retired_providers.extend(providers)
        await self.close_retired()

    async def aclose_shared(self) -> None:
        """Close what each loaded driver keeps for the whole process."""
        loaded = self._catalog.loaded_classes()
        for provider_class in sorted(loaded, key=lambda cls: cls.__qualname__):
            try:
                await provider_class.aclose_shared()
            except Exception:
                logger.warning(
                    "[infra] error closing what %s shares",
                    provider_class.__qualname__,
                    exc_info=True,
                )

    async def close_retired(self) -> None:
        retired, self.retired_providers = self.retired_providers, []
        for provider in reversed(retired):
            try:
                await provider.aclose()
            except Exception:
                logger.warning(
                    "[infra] error closing %s/%s",
                    provider.capability,
                    provider.name,
                    exc_info=True,
                )
