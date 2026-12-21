"""Home Assistant REST adapter.

Uses only the documented endpoint  GET {ha}/api/states/<entity_id>  with
`Authorization: Bearer <long-lived access token>`. Response: {entity_id, state, attributes,
last_changed, last_updated, ...}; 404 = entity does not exist, 401 = bad token, 503 = HA shutting down.
Reading fetches request only configured entities. Entity discovery separately calls GET /api/states,
filters to sensor IDs, and sends only IDs, friendly names and units to the backend; sensor states
and unrelated attributes are not retained.
"""
import logging
import math
from datetime import datetime
from urllib.parse import quote

import httpx

from .base import AdapterError, Mapping, Sample

log = logging.getLogger("sa.ha")


class HomeAssistantAdapter:
    name = "homeassistant"

    def __init__(self, base_url: str, token: str, client: httpx.Client | None = None):
        self.client = client or httpx.Client(base_url=base_url, timeout=10.0)
        self.client.headers["Authorization"] = f"Bearer {token}"
        self.missing: set[str] = set()

    def read(self, mappings: list[Mapping], now: datetime) -> list[Sample]:
        out = []
        for m in mappings:
            try:
                r = self.client.get(f"/api/states/{quote(m.entity_id, safe='._')}")
            except httpx.HTTPError as e:
                raise AdapterError("unreachable", f"Home Assistant unreachable ({type(e).__name__})") from None
            if r.status_code == 401:
                raise AdapterError("auth_failed", "Home Assistant rejected the access token (401)")
            if r.status_code == 404:
                if m.entity_id not in self.missing:
                    log.warning("entity %s not found in Home Assistant", m.entity_id)
                    self.missing.add(m.entity_id)
                out.append(Sample(m.mapping_id, now, None, None, "unavailable"))
                continue
            if r.status_code != 200:
                raise AdapterError("unreachable" if r.status_code >= 500 else "error",
                                   f"Home Assistant returned HTTP {r.status_code}")
            self.missing.discard(m.entity_id)
            out.append(self._sample(m, r.json(), now))
        return out

    def discover_entities(self) -> list[dict[str, str | None]]:
        """List selectable HA sensor IDs without forwarding their current states or attributes."""
        try:
            r = self.client.get("/api/states")
        except httpx.HTTPError as e:
            raise AdapterError("unreachable", f"Home Assistant entity discovery failed ({type(e).__name__})") from None
        if r.status_code == 401:
            raise AdapterError("auth_failed", "Home Assistant rejected the access token (401)")
        if r.status_code != 200:
            raise AdapterError("unreachable" if r.status_code >= 500 else "error",
                               f"Home Assistant entity discovery returned HTTP {r.status_code}")
        try:
            states = r.json()
        except ValueError as e:
            raise AdapterError("error", "Home Assistant entity discovery returned invalid JSON") from e
        if not isinstance(states, list):
            raise AdapterError("error", "Home Assistant entity discovery returned an invalid response")
        entities = []
        for item in states:
            if not isinstance(item, dict):
                continue
            entity_id = item.get("entity_id")
            if not isinstance(entity_id, str) or not entity_id.startswith("sensor."):
                continue
            attributes = item.get("attributes")
            if not isinstance(attributes, dict):
                attributes = {}
            entities.append({
                "entity_id": entity_id,
                "friendly_name": attributes.get("friendly_name") if isinstance(attributes.get("friendly_name"), str) else None,
                "unit": attributes.get("unit_of_measurement") if isinstance(attributes.get("unit_of_measurement"), str) else None,
                "device_class": attributes.get("device_class") if isinstance(attributes.get("device_class"), str) else None,
            })
        return entities

    @staticmethod
    def _sample(m: Mapping, body: dict, now: datetime) -> Sample:
        state = body.get("state")
        unit = (body.get("attributes") or {}).get("unit_of_measurement")
        if state == "unavailable":
            return Sample(m.mapping_id, now, None, None, "unavailable")
        if state in ("unknown", None, ""):
            return Sample(m.mapping_id, now, None, None, "unknown")
        try:
            v = float(state)
        except (TypeError, ValueError):
            return Sample(m.mapping_id, now, None, None, "unknown")  # non-numeric state for a numeric metric
        if not math.isfinite(v):
            return Sample(m.mapping_id, now, None, None, "unknown")
        return Sample(m.mapping_id, now, v, unit, "good")
