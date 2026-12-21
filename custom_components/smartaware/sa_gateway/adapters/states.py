"""Adapter for running INSIDE Home Assistant (the SmartAware integration): reads states handed over by a
function instead of calling Home Assistant's REST API, so no access token is needed.

`fetch(entity_ids)` returns HA states as dicts {entity_id, state, attributes}; `entity_ids=None` means all
states. It runs in the gateway's own thread; the integration makes it read Home Assistant safely on
Home Assistant's event loop. A missing entity is a reading with quality "unavailable", never a zero.
"""
import logging
from datetime import datetime
from typing import Callable

from .base import AdapterError, Mapping, Sample
from .homeassistant import HomeAssistantAdapter, catalogue

log = logging.getLogger("sa.ha")

Fetch = Callable[[list[str] | None], list[dict]]


class StatesAdapter:
    name = "ha_integration"

    def __init__(self, fetch: Fetch):
        self.fetch = fetch
        self.missing: set[str] = set()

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
            out.append(HomeAssistantAdapter._sample(m, body, now))
        return out

    def discover_entities(self) -> list[dict[str, str | None]]:
        return catalogue(self._get(None))
