"""Adapter for running INSIDE Home Assistant (the SmartAware integration): reads states handed over by a
function instead of calling Home Assistant's REST API, so no access token is needed.

`fetch(entity_ids)` returns HA states as dicts {entity_id, state, attributes}; `entity_ids=None` means all
states. It runs in the gateway's own thread; the integration makes it read Home Assistant safely on
Home Assistant's event loop. A missing entity is a reading with quality "unavailable", never a zero.

Gate controllers: `call(service, entity_id, data)` carries out a command through Home Assistant, and the integration
hands every state change of a watched entity to `record()`, so a remote press shorter than the poll is not missed.
"""
import logging
import threading
from collections import deque
from datetime import datetime
from typing import Callable

from .base import AdapterError, Mapping, Sample, state_to_sample
from .homeassistant import catalogue

log = logging.getLogger("sa.ha")

Fetch = Callable[[list[str] | None], list[dict]]
Call = Callable[[str, str, dict], None]


class StatesAdapter:
    name = "ha_integration"

    def __init__(self, fetch: Fetch, call: Call | None = None):
        self.fetch = fetch
        self.missing: set[str] = set()
        self.watched: set[str] = set()          # entities whose every change is kept (gate "change" readings)
        self._changes: deque = deque(maxlen=2000)
        self._lock = threading.Lock()
        if call is not None:
            self.call = call

    def record(self, entity_id: str, state: dict, when: datetime) -> None:
        """Called by the integration (on Home Assistant's loop) for every change of a watched entity."""
        if entity_id in self.watched:
            with self._lock:
                self._changes.append((entity_id, state, when))

    def drain_changes(self, mappings: list[Mapping]) -> list[Sample]:
        by = {}
        for m in mappings:
            by.setdefault(m.entity_id, []).append(m)
        self.watched = set(by)
        with self._lock:
            items, self._changes = list(self._changes), deque(maxlen=2000)
        return [state_to_sample(m, state, when) for eid, state, when in items for m in by.get(eid, [])]

    def execute(self, service: str, entity_id: str, data: dict) -> None:
        call = getattr(self, "call", None)
        if call is None:
            raise AdapterError("error", "operating devices is not available here")
        try:
            call(service, entity_id, data)
        except Exception as e:  # noqa: BLE001 - Home Assistant refused (entity gone, bad value, not allowed)
            raise AdapterError("error", f"Home Assistant refused the command ({type(e).__name__}: {str(e)[:120]})") from None

    def _get(self, ids: list[str] | None) -> list[dict]:
        try:
            return self.fetch(ids)
        except Exception as e:  # noqa: BLE001 - Home Assistant itself failed (shutting down, overloaded)
            raise AdapterError("error", f"reading Home Assistant failed ({type(e).__name__})") from None

    def read(self, mappings: list[Mapping], now: datetime) -> list[Sample]:
        found = {s.get("entity_id"): s for s in self._get(sorted({m.entity_id for m in mappings}))}
        out = []
        for m in mappings:
            body = found.get(m.entity_id)
            if body is None:
                if m.entity_id not in self.missing:
                    log.warning("entity %s not found in Home Assistant", m.entity_id)
                    self.missing.add(m.entity_id)
                out.append(Sample(m.mapping_id, now, None, None, "unavailable"))
                continue
            self.missing.discard(m.entity_id)
            out.append(state_to_sample(m, body, now))
        return out

    def discover_entities(self) -> list[dict[str, str | None]]:
        return catalogue(self._get(None))
