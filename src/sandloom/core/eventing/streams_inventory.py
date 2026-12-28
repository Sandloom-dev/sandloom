"""Streams bus diagnostics: subscription inventory, group gauges, audience checks."""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
import time
from dataclasses import replace
from typing import (
    Any,
)
from weakref import WeakKeyDictionary

from prometheus_client import Counter, Gauge

from sandloom.core.eventing.bus_base import BaseEventBus
from sandloom.core.infra.ports.eventbus import ConsumerInfo, GroupInfo

logger = logging.getLogger("sandloom.core.eventing.event_bus")


_VERSION_SUFFIX_RE = re.compile(r"^(?P<base>.+)\.v[0-9]+$")

_METRIC_NO_CONSUMERS = Counter(
    "sandloom_events_published_without_consumers_total",
    "Publishes to a channel with no live consumer group in the inventory",
    ["channel"],
)
_METRIC_VERSION_STARVATION = Counter(
    "sandloom_events_version_starvation_total",
    "Publishes to one channel version while another version's consumers starve",
    ["channel", "starved"],
)
_GAUGE_GROUP_LAG = Gauge(
    "sandloom_streams_group_lag",
    "Entries in the stream not yet delivered to the consumer group",
    ["stream", "group"],
    multiprocess_mode="livemax",
)
_GAUGE_GROUP_PENDING = Gauge(
    "sandloom_streams_group_pending",
    "Entries delivered to the consumer group but not yet acknowledged",
    ["stream", "group"],
    multiprocess_mode="livemax",
)
_GAUGE_GROUP_OLDEST_AGE = Gauge(
    "sandloom_streams_group_oldest_unacked_age_seconds",
    "Age of the oldest entry the consumer group has not acknowledged (0 = none)",
    ["stream", "group"],
    multiprocess_mode="livemostrecent",
)


def _channel_base(channel: str) -> str | None:
    """``billing.paid.v2`` -> ``billing.paid`` (``None`` if unversioned)."""
    match = _VERSION_SUFFIX_RE.match(channel)
    return match.group("base") if match else None


_CONSUMERS_CACHE: WeakKeyDictionary[Any, tuple[float, list[ConsumerInfo]]] = (
    WeakKeyDictionary()
)


def _accepts_group_info(fn: Any) -> bool:
    """True when ``oldest_unacked_age_seconds`` accepts a ``group_info`` kwarg."""
    if fn is None:
        return False
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return "group_info" in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


class _StreamsInventory(BaseEventBus):
    """Inventory heartbeat, lag / pending / age gauges, publish audience check."""

    _transport: Any
    _features: frozenset[str]
    _inventory_info: dict[tuple[str, str], ConsumerInfo]
    _group_stats: dict[tuple[str, str], dict[str, Any]]
    _last_published: dict[str, float]
    _audience_checked: dict[str, float]
    _oldest_age_accepts_group_info: bool = False

    # Per-channel throttle for the publish-side "anyone listening?" check.
    _AUDIENCE_CHECK_SECONDS = 60.0
    _AUDIENCE_DELAY_SECONDS = 1.0

    def _schedule_audience_check(self, channel: str) -> None:
        """Run :meth:`_check_audience` off the publish path (throttled).

        Delayed slightly so the sibling versions of a dual-publish (written
        back-to-back) are all recorded before the starvation check looks.
        """
        if "inventory" not in self._features:
            return
        now = time.monotonic()
        window = self._AUDIENCE_CHECK_SECONDS
        if now - self._audience_checked.get(channel, float("-inf")) < window:
            return
        self._audience_checked[channel] = now

        async def _later() -> None:
            await asyncio.sleep(self._AUDIENCE_DELAY_SECONDS)
            await self._check_audience(channel)

        self._track_task(asyncio.create_task(_later()))

    async def _check_audience(self, channel: str) -> None:
        """Warn (throttled) when a publish has no live consumer to read it.

        Two silent-starvation shapes are surfaced from the shared subscription
        inventory: (a) nobody is subscribed to ``channel`` at all, and (b) the
        channel's OTHER versions have live consumers this process no longer
        publishes to -- the v1 -> v2 rollout where a producer switched to
        ``.v2`` while another service still consumes ``.v1`` (dual-publish with
        ``publish_event_versions`` until every consumer has migrated).
        Best-effort and never raises: diagnostics must not fail a publish.
        """
        if "inventory" not in self._features:
            return
        now = time.monotonic()
        window = self._AUDIENCE_CHECK_SECONDS
        try:
            consumers = await self._list_consumers_cached(now, window)
        except Exception:  # noqa: BLE001 - diagnostics only
            return
        if not consumers:
            return  # no inventory at all (not populated by any consumer yet)
        streams: dict[str, ConsumerInfo] = {}
        for entry in consumers:
            streams.setdefault(entry.stream, entry)
        if channel not in streams:
            _METRIC_NO_CONSUMERS.labels(channel=channel).inc()
            logger.warning(
                "published to %s but no live consumer group is registered for it "
                "(events are retained only for the stream retention window)",
                channel,
            )
        base = _channel_base(channel)
        if base is None:
            return
        for stream, entry in sorted(streams.items()):
            if stream == channel or _channel_base(stream) != base:
                continue
            last = self._last_published.get(stream)
            if last is not None and now - last < window * 2:
                continue  # dual-publishing: the sibling version is still fed
            _METRIC_VERSION_STARVATION.labels(channel=channel, starved=stream).inc()
            logger.warning(
                "published to %s while consumer group %s (module=%s service=%s) "
                "still reads %s, which this process no longer publishes: those "
                "consumers starve. Dual-publish both versions "
                "(publish_event_versions) until every consumer migrated.",
                channel,
                entry.group,
                entry.module,
                entry.service,
                stream,
            )

    async def _list_consumers_cached(
        self, now: float, window: float
    ) -> list[ConsumerInfo]:
        """Process-wide 60s snapshot of ``list_consumers()`` per transport."""
        transport = self._transport
        try:
            cached = _CONSUMERS_CACHE.get(transport)
        except TypeError:
            return list(await transport.list_consumers())
        if cached is not None and now - cached[0] < window:
            return cached[1]
        consumers = list(await transport.list_consumers())
        _CONSUMERS_CACHE[transport] = (now, consumers)
        return consumers

    def group_stats(self, channel: str, group: str) -> dict[str, Any] | None:
        """Last observed lag / pending of a local subscription's group."""
        stats = self._group_stats.get((channel, group))
        return dict(stats) if stats is not None else None

    async def _observe_oldest_age(
        self, channel: str, group: str, group_info: GroupInfo | None = None
    ) -> None:
        """Refresh the group's oldest-unacked age.

        When the already-fetched ``GroupInfo`` shows both ``pending == 0`` and
        ``lag == 0``, the age is known to be ``0.0`` without calling the
        transport. On non-idle groups, ``group_info`` is forwarded when the
        transport accepts it so the transport skips its redundant metadata read.
        """
        if "inspection" not in self._features:
            return
        if group_info is not None and group_info.pending == 0 and group_info.lag == 0:
            age: float | None = 0.0
        else:
            try:
                if group_info is not None and self._oldest_age_accepts_group_info:
                    age = await self._transport.oldest_unacked_age_seconds(
                        channel, group, group_info=group_info
                    )
                else:
                    age = await self._transport.oldest_unacked_age_seconds(
                        channel, group
                    )
            except Exception:  # diagnostics only
                logger.debug("oldest-unacked age probe failed", exc_info=True)
                return
        if age is not None:
            _GAUGE_GROUP_OLDEST_AGE.labels(stream=channel, group=group).set(age)
            stats = self._group_stats.get((channel, group))
            if stats is not None:
                stats["oldest_unacked_age_seconds"] = age

    async def _heartbeat(self, channel: str, group: str) -> None:
        """Refresh the group lag/pending gauges and the inventory entry.

        The inventory entry carries the group's ``last_delivered_id``: a
        process that lost its in-memory position recreates a group lost to
        NOGROUP there instead of at ``"$"`` (see the Streams transport).
        """
        info = self._inventory_info.get((channel, group))
        groups: list[GroupInfo] = []
        if "inspection" in self._features:
            try:
                groups = await self._transport.group_info(channel)
            except Exception:  # noqa: BLE001 - diagnostics only
                groups = []
        for item in groups:
            if item.group != group:
                continue
            lag, pending = item.lag, item.pending
            self._group_stats[(channel, group)] = {
                "lag": lag,
                "pending": pending,
                "observed_at": time.time(),
            }
            if lag is not None:
                _GAUGE_GROUP_LAG.labels(stream=channel, group=group).set(lag)
            if pending is not None:
                _GAUGE_GROUP_PENDING.labels(stream=channel, group=group).set(pending)
            await self._observe_oldest_age(channel, group, item)
            if info is not None and item.last_delivered_id:
                info = replace(info, last_delivered_id=item.last_delivered_id)
                self._inventory_info[(channel, group)] = info
        if info is not None and "inventory" in self._features:
            try:
                await self._transport.register_consumer(channel, group, info)
            except Exception:  # diagnostics only
                logger.debug("inventory heartbeat failed", exc_info=True)
