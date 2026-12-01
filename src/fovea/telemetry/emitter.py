"""Build validated v0 events and hand them to the host's single telemetry sink."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Protocol

from fovea.telemetry.events import (
    QUALITIES,
    SCHEMA_VERSION,
    TelemetryError,
    clean_context,
    clean_event_fields,
)

Event = dict[str, Any]


class TelemetrySink(Protocol):
    def append(self, event: Event) -> Event:
        """Assign `host_id` and `seq` under the writer lock, persist, and return the stored event."""
        ...


def _ms(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{when.microsecond // 1000:03d}Z"


class Emitter:
    def __init__(
        self,
        sink: TelemetrySink | None,
        *,
        enabled: bool = True,
        pool: str = "personal",
        producer: str = "fovea",
        producer_version: str = "",
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sink = sink
        self._enabled = enabled and sink is not None
        self._pool = pool
        self._producer = producer
        self._producer_version = producer_version
        self._clock = clock

    @property
    def enabled(self) -> bool:
        return self._enabled

    def build(
        self,
        event_type: str,
        fields: dict[str, Any],
        *,
        context: dict[str, Any] | None = None,
        quality: str = "measured",
        time: datetime | None = None,
    ) -> Event:
        if quality not in QUALITIES:
            raise TelemetryError(f"quality must be one of {list(QUALITIES)}")
        now = self._clock()
        event: Event = {
            "schema_version": SCHEMA_VERSION,
            "event_id": uuid.uuid4().hex,
            "type": event_type,
            "time": _ms(time or now),
            "logged_at": _ms(now),
            "pool": self._pool,
            "producer": self._producer,
            "producer_version": self._producer_version,
            "quality": quality,
        }
        event.update(clean_context(context or {}))
        event.update(clean_event_fields(event_type, fields))
        return event

    def emit(
        self,
        event_type: str,
        fields: dict[str, Any],
        *,
        context: dict[str, Any] | None = None,
        quality: str = "measured",
    ) -> Event | None:
        """Validate and persist one event. Raises TelemetryError on any failure; None when disabled."""
        if not self._enabled or self._sink is None:
            return None
        event = self.build(event_type, fields, context=context, quality=quality)
        try:
            return self._sink.append(event)
        except TelemetryError:
            raise
        except Exception as exc:
            raise TelemetryError(f"telemetry write failed for {event_type}: {exc}") from exc

    def emit_best_effort(
        self,
        event_type: str,
        fields: dict[str, Any],
        *,
        context: dict[str, Any] | None = None,
    ) -> Event | None:
        """Emit an event whose loss must never block the calling command."""
        try:
            return self.emit(event_type, fields, context=context)
        except TelemetryError:
            return None


DISABLED = Emitter(None, enabled=False)
