"""Redis Streams transport: consumer groups, NOGROUP recovery, ownership, inventory."""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from dataclasses import asdict
from typing import Any

import meteorjson

from sandloom.driverkit import (
    ConsumerInfo,
    GroupInfo,
    GroupOwnedElsewhere,
    GroupOwner,
    StreamInfo,
    observe,
)
from sandloom.driverkit._builtin_streams import INVENTORY_STALE_SECONDS
from sandloom.driverkit.eventbus_support import (
    owner_conflict_message,
    owners_match,
)
from sandloom_redis.eventbus.streams_transport_base import (
    REPLY_WRONGTYPE,
    _as_int,
    _backend_errors,
    _is_absent,
    _mapped,
    _stream_id_key,
    _StreamsTransportBase,
)

logger = logging.getLogger("sandloom.core.eventing.transport")


_METRIC_GROUP_RECREATED = observe.counter(
    "streams_group_recreated_total",
    "Streams consumer groups recreated after NOGROUP (stream/group deleted)",
    ("stream",),
)
_METRIC_GROUP_RECREATED_AT_TAIL = observe.counter(
    "streams_group_recreated_at_tail_total",
    "Streams consumer groups recreated at '$' after NOGROUP because no last "
    "delivered position was known (entries published meanwhile are skipped)",
    ("stream",),
)


class _StreamsGroups(_StreamsTransportBase):
    """Group lifecycle and diagnostics, group ownership, subscription inventory."""

    @_mapped
    async def ensure_group(
        self,
        stream: str,
        group: str,
        *,
        start_id: str = "0",
    ) -> None:
        client = await self._client()
        try:
            # MKSTREAM so the group can be created before the first publish.
            await client.xgroup_create(
                self.key(stream), group, id=start_id, mkstream=True
            )
        except Exception as exc:
            if "BUSYGROUP" not in str(exc):
                raise
        self._groups.add((stream, group))
        if (stream, group) not in self._last_delivered:
            # Remember where the group stands, so a later NOGROUP recovery
            # resumes there (see ``_recreate_group``).
            for g in await self._xinfo_groups(client, stream):
                if str(g.get("name")) == group and g.get("last-delivered-id"):
                    self._last_delivered[(stream, group)] = (
                        str(g.get("last-delivered-id")),
                        None,
                    )

    async def _inventory_position(
        self, client: Any, stream: str, group: str
    ) -> str | None:
        """The last delivered id heartbeated into the subscription inventory."""
        try:
            raw = await client.hget(
                f"{self._prefix}{self.INVENTORY_KEY}", f"{stream}|{group}"
            )
            entry = meteorjson.loads(raw) if raw else None
        except ValueError:  # an undecodable record: unknown position
            return None
        except _backend_errors() as exc:
            # HGET of a missing field answers nil; only a key of another type
            # reads as "no position". A BUSY / MASTERDOWN is a server in
            # trouble: it must not recreate the group at '$'.
            if not _is_absent(exc, REPLY_WRONGTYPE):
                raise
            return None
        if isinstance(entry, dict) and entry.get("last_delivered_id"):
            return str(entry["last_delivered_id"])
        return None

    async def _stream_reset_behind(
        self, client: Any, stream: str, position: str, envelope_id: str | None
    ) -> bool:
        """True if the stream was rebuilt under ``position`` (read it all).

        Its newest id is BELOW the position (a reset whose ids restarted
        lower), or the entry AT the position is another event than the one
        delivered there (rebuilt within the same millisecond).
        """
        key = self.key(stream)
        try:
            newest = await client.xrevrange(key, count=1)
        except _backend_errors() as exc:
            # XREVRANGE of a missing key answers an empty list; a key of
            # another type holds no stream to compare: keep the position.
            if not _is_absent(exc, REPLY_WRONGTYPE):
                raise
            return False
        if not newest:
            return False
        if _stream_id_key(str(newest[0][0])) < _stream_id_key(position):
            return True
        if envelope_id is None:
            return False
        raw = await self._fetch_raw(client, stream, position)
        if raw is None:
            return False  # trimmed / deleted entry: the position still holds
        try:
            decoded = meteorjson.loads(raw)
        except Exception:  # noqa: BLE001 - undecodable entry: position holds
            return True
        return not (isinstance(decoded, dict) and str(decoded.get("id")) == envelope_id)

    async def _recreate_group(self, stream: str, group: str) -> None:
        """Invalidate the cached group and recreate it after a NOGROUP.

        Recreated at the group's last delivered position — known from this
        process's own deliveries / ``ensure_group``, else from the
        subscription inventory heartbeat — never from ``"0"``, which replayed
        the whole stream retention (7 days) while the cache inbox dedupes only
        24 h. Entries published after that position (including between a key
        deletion and this recovery: the first ``XADD`` re-creates a bare
        stream without our group) are delivered. A stream rebuilt under the
        position (ids behind it, or another event at it) holds only new
        entries and is read from its start. With no known position the group
        is recreated at ``"$"`` — loudly (error log +
        ``streams_group_recreated_at_tail_total``): entries published while
        the group was missing are skipped; the outbox still holds them for
        ``sandloom outbox requeue``.
        """
        key = (stream, group)
        self._groups.discard(key)
        self._last_reclaim.pop(key, None)
        self._reclaim_cursors.pop(key, None)
        for cursor_key in list(self._pending_cursors):
            if cursor_key[:2] == key:
                self._pending_cursors.pop(cursor_key, None)
        # The PEL went with the group: rescan instead of trusting the set.
        self._outstanding.pop(key, None)
        self._pel_known = {ck for ck in self._pel_known if ck[:2] != key}
        _METRIC_GROUP_RECREATED.labels(stream=stream).inc()
        client = await self._client()
        position, envelope_id = self._last_delivered.get(key, (None, None))
        source = "this process"
        if position is None:
            position = await self._inventory_position(client, stream, group)
            source = "the subscription inventory"
        if position is None:
            create_id = "$"
            _METRIC_GROUP_RECREATED_AT_TAIL.labels(stream=stream).inc()
            logger.error(
                "Streams consumer group missing (NOGROUP) and its last delivered "
                "position is unknown; recreating at '$' stream=%s group=%s — "
                "entries published while it was missing are SKIPPED (requeue "
                "them from the outbox if needed)",
                stream,
                group,
            )
        elif await self._stream_reset_behind(client, stream, position, envelope_id):
            create_id = "0"
            logger.warning(
                "Streams consumer group missing (NOGROUP) and the stream was "
                "rebuilt under its last delivered position %s; recreating from "
                "the start of the new stream stream=%s group=%s",
                position,
                stream,
                group,
            )
        else:
            create_id = position
            logger.warning(
                "Streams consumer group missing (NOGROUP); recreating at its "
                "last delivered position %s (from %s) stream=%s group=%s",
                position,
                source,
                stream,
                group,
            )
        try:
            await client.xgroup_create(
                self.key(stream), group, id=create_id, mkstream=True
            )
        except Exception as exc:
            if "BUSYGROUP" not in str(exc):
                raise
        self._groups.add(key)

    @_mapped
    async def group_info(self, stream: str) -> list[GroupInfo]:
        """Groups of ``stream``: pending, lag (Redis >= 7), last-delivered id."""
        client = await self._client()
        info: list[GroupInfo] = []
        for g in await self._xinfo_groups(client, stream):
            known = self._last_delivered.get((stream, str(g.get("name"))))
            last_delivered = g.get("last-delivered-id")
            if last_delivered and (known is None or known[0] != str(last_delivered)):
                self._last_delivered[(stream, str(g.get("name")))] = (
                    str(last_delivered),
                    None,
                )
            info.append(
                GroupInfo(
                    group=str(g.get("name")),
                    consumers=_as_int(g.get("consumers")),
                    pending=_as_int(g.get("pending")),
                    last_delivered_id=(
                        None if last_delivered is None else str(last_delivered)
                    ),
                    lag=_as_int(g.get("lag")),
                )
            )
        return info

    @_mapped
    async def stream_info(self, stream: str) -> StreamInfo:
        """Length and newest entry id/age of ``stream`` (diagnostics)."""
        client = await self._client()
        key = self.key(stream)
        length = 0
        last_id: str | None = None
        try:
            length = int(await client.xlen(key))
            newest = await client.xrevrange(key, count=1)
            if newest:
                last_id = str(newest[0][0])
        except _backend_errors() as exc:
            if not _is_absent(exc, REPLY_WRONGTYPE):  # holds no stream: empty
                raise
        age: float | None = None
        if last_id:
            try:
                age = max(0.0, time.time() - int(last_id.split("-", 1)[0]) / 1000)
            except ValueError:
                age = None
        return StreamInfo(length=length, last_id=last_id, last_entry_age_seconds=age)

    @_mapped
    async def oldest_unacked_age_seconds(
        self, stream: str, group: str, group_info: GroupInfo | None = None
    ) -> float | None:
        """``XINFO GROUPS`` (skipped when ``group_info`` is given) plus at most
        one O(1)/O(log N) command.

        Entry ids carry their append time (``<ms>-<seq>``), so the age of the
        oldest unacknowledged entry needs no payload read: the ``XPENDING``
        summary, else the first entry after the group's last delivered id.
        """
        client = await self._client()
        key = self.key(stream)
        if group_info is not None:
            pending = group_info.pending
            lag = group_info.lag
            last_delivered_id = group_info.last_delivered_id
        else:
            found = next(
                (
                    g
                    for g in await self._xinfo_groups(client, stream)
                    if str(g.get("name")) == group
                ),
                None,
            )
            if found is None:
                return None
            pending = _as_int(found.get("pending"))
            lag = _as_int(found.get("lag"))
            last = found.get("last-delivered-id")
            last_delivered_id = None if last is None else str(last)
        oldest: str | None = None
        if pending:
            summary = await client.xpending(key, group)
            if isinstance(summary, Mapping) and summary.get("min"):
                oldest = str(summary["min"])
        elif lag != 0:
            # lag None = unknown (Redis < 7 or an inexact counter): look.
            start = f"({last_delivered_id}" if last_delivered_id else "-"
            entries = await client.xrange(key, min=start, count=1)
            if entries:
                oldest = str(entries[0][0])
        if oldest is None:
            return 0.0
        try:
            appended_ms = int(oldest.split("-", 1)[0])
        except ValueError:
            return None
        return max(0.0, time.time() - appended_ms / 1000)

    # -- ownership + inventory ---------------------------------------------
    @staticmethod
    def _owner_from(raw: Any) -> GroupOwner | None:
        """The owner a stored marker records (``None``: corrupt or foreign)."""
        if not isinstance(raw, dict):
            return None
        service = raw.get("service")
        return GroupOwner(
            module=str(raw.get("module") or ""),
            database=str(raw.get("database") or ""),
            service=None if service is None else str(service),
        )

    @staticmethod
    def _owner_marker(stream: str, owner: GroupOwner) -> str:
        """The stored form: the owner plus its stream (it makes a key splittable)."""
        return meteorjson.dumps({**asdict(owner), "channel": stream}).decode()

    @_mapped
    async def claim_group_owner(
        self, stream: str, group: str, owner: GroupOwner
    ) -> None:
        client = await self._client()
        key = self._owner_key(stream, group)
        value = self._owner_marker(stream, owner)
        for _ in range(2):
            if await client.set(key, value, nx=True):
                return
            raw = await client.get(key)
            if raw is None:
                continue  # released concurrently: retry the claim once
            try:
                existing = self._owner_from(meteorjson.loads(raw))
            except Exception:  # noqa: BLE001 - corrupt marker: re-own it
                await client.set(key, value)
                return
            if existing is None or owners_match(existing, owner):
                return
            raise GroupOwnedElsewhere(
                owner_conflict_message(stream, group, existing, owner),
                capability="eventbus",
            )

    @_mapped
    async def group_owner(self, stream: str, group: str) -> GroupOwner | None:
        client = await self._client()
        raw = await client.get(self._owner_key(stream, group))
        if raw is None:
            return None
        try:
            return self._owner_from(meteorjson.loads(raw))
        except Exception:  # noqa: BLE001 - corrupt record reads as absent
            return None

    @_mapped
    async def release_group_owner(self, stream: str, group: str) -> bool:
        """Forget the owner of ``(stream, group)`` (operator, after a move)."""
        client = await self._client()
        return bool(await client.delete(self._owner_key(stream, group)))

    @_mapped
    async def list_group_owners(self) -> list[tuple[str, str, GroupOwner]]:
        client = await self._client()
        marker = f"{self._prefix}sandloom:group-owner:"
        out: list[tuple[str, str, GroupOwner]] = []
        async for raw_key in client.scan_iter(match=f"{marker}*", count=500):
            key = raw_key.decode() if isinstance(raw_key, bytes) else str(raw_key)
            raw = await client.get(key)
            if raw is None:
                continue
            try:
                stored = meteorjson.loads(raw)
            except Exception:  # noqa: BLE001, S112 - corrupt marker: not listed
                continue
            owner = self._owner_from(stored)
            if owner is None:
                continue
            rest = key[len(marker) :]
            stream = str(stored.get("channel") or "")
            if not stream or not rest.startswith(f"{stream}:"):
                stream, _, _ = rest.partition(":")
            out.append((stream, rest[len(stream) + 1 :], owner))
        return sorted(out, key=lambda e: (e[0], e[1]))

    @_mapped
    async def transfer_group_owner(
        self, stream: str, group: str, *, expected: GroupOwner, owner: GroupOwner
    ) -> bool:
        client = await self._client()
        key = self._owner_key(stream, group)
        raw = await client.get(key)
        if raw is None:
            return False
        try:
            current = self._owner_from(meteorjson.loads(raw))
        except Exception:  # noqa: BLE001 - corrupt record never matches
            return False
        if current != expected:
            return False
        # Compare-and-set: only if the marker still holds what we read.
        script = (
            "if redis.call('GET', KEYS[1]) == ARGV[1] then "
            "redis.call('SET', KEYS[1], ARGV[2]) return 1 end return 0"
        )
        old = raw.decode() if isinstance(raw, bytes) else str(raw)
        new = self._owner_marker(stream, owner)
        return bool(await client.eval(script, 1, key, old, new))

    @_mapped
    async def register_consumer(
        self, stream: str, group: str, info: ConsumerInfo
    ) -> None:
        client = await self._client()
        entry = {
            **asdict(info),
            "stream": stream,
            "group": group,
            "last_seen": time.time(),
        }
        entry.pop("stale")
        await client.hset(
            f"{self._prefix}{self.INVENTORY_KEY}",
            f"{stream}|{group}",
            meteorjson.dumps(entry).decode(),
        )

    @_mapped
    async def list_consumers(
        self, *, include_stale: bool = False
    ) -> list[ConsumerInfo]:
        client = await self._client()
        raw = await client.hgetall(f"{self._prefix}{self.INVENTORY_KEY}")
        cutoff = time.time() - INVENTORY_STALE_SECONDS
        entries: list[ConsumerInfo] = []
        for value in (raw or {}).values():
            try:
                entry = meteorjson.loads(value)
            except Exception:  # noqa: BLE001, S112 - skip a corrupt entry
                continue
            if not isinstance(entry, dict):
                continue
            seen = float(entry.get("last_seen", 0) or 0)
            stale = seen < cutoff
            if not (include_stale or not stale):
                continue
            service = entry.get("service")
            consumer = entry.get("consumer")
            last = entry.get("last_delivered_id")
            entries.append(
                ConsumerInfo(
                    stream=str(entry.get("stream") or ""),
                    group=str(entry.get("group") or ""),
                    module=str(entry.get("module") or ""),
                    database=str(entry.get("database") or ""),
                    service=None if service is None else str(service),
                    consumer=None if consumer is None else str(consumer),
                    last_delivered_id=None if last is None else str(last),
                    last_seen=seen,
                    stale=stale,
                )
            )
        entries.sort(key=lambda e: (e.stream, e.group))
        return entries

    @_mapped
    async def forget_consumer(self, stream: str, group: str) -> bool:
        """Drop an inventory entry (operator cleanup of a retired consumer)."""
        client = await self._client()
        inventory = f"{self._prefix}{self.INVENTORY_KEY}"
        return bool(await client.hdel(inventory, f"{stream}|{group}"))
