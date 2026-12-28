"""Home Assistant REST adapter.

Uses only the documented endpoint  GET {ha}/api/states/<entity_id>  with
`Authorization: Bearer <long-lived access token>`. Response: {entity_id, state, attributes,
last_changed, last_updated, ...}; 404 = entity does not exist, 401 = bad token, 503 = HA shutting down.
Reading fetches request only configured entities. Entity discovery separately calls GET /api/states,
filters to sensor IDs, and sends only IDs, friendly names and units to the backend; sensor states
and unrelated attributes are not retained.
"""
import logging
from datetime import datetime
from urllib.parse import quote

import httpx

from .base import AdapterError, Mapping, Sample, state_to_sample

# Entity domains offered when linking sensors (gate controllers use all of them; buttons are only operated)
DOMAINS = ("sensor", "binary_sensor", "select", "number", "text", "button", "switch", "update")
MANY = 8   # more entities than this: one GET /api/states instead of one request each

log = logging.getLogger("sa.ha")


class HomeAssistantAdapter:
    name = "homeassistant"

    def __init__(self, base_url: str, token: str, client: httpx.Client | None = None):
        self.client = client or httpx.Client(base_url=base_url, timeout=10.0)
        self.client.headers["Authorization"] = f"Bearer {token}"
        self.missing: set[str] = set()

    def read(self, mappings: list[Mapping], now: datetime) -> list[Sample]:
        if len(mappings) > MANY:
            found = {s.get("entity_id"): s for s in self._all_states() if isinstance(s, dict)}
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
                out.append(self._sample(m, body, now))
            return out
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
        return catalogue(self._all_states())

    def execute(self, service: str, entity_id: str, data: dict) -> None:
        """Call one Home Assistant service (POST /api/services/<domain>/<service>) for one entity."""
        domain, name = service.split(".", 1)
        try:
            r = self.client.post(f"/api/services/{domain}/{name}", json={"entity_id": entity_id, **data})
        except httpx.HTTPError as e:
            raise AdapterError("unreachable", f"Home Assistant unreachable ({type(e).__name__})") from None
        if r.status_code == 401:
            raise AdapterError("auth_failed", "Home Assistant rejected the access token (401)")
        if r.status_code >= 300:
            raise AdapterError("error", f"Home Assistant refused the command (HTTP {r.status_code})")

    def _all_states(self) -> list:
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
        return states

    @staticmethod
    def _sample(m: Mapping, body: dict, now: datetime) -> Sample:
        return state_to_sample(m, body, now)


def _version(v) -> str | None:
    return v.strip()[:120] if isinstance(v, str) and v.strip() else None


def _words(v, n: int) -> str | None:
    return " ".join(v.split())[:n] if isinstance(v, str) and v.strip() else None


def _link(v) -> str | None:
    """A release-notes address: plain https/http only, never anything a browser would run."""
    return v.strip()[:255] if isinstance(v, str) and v.strip().lower().startswith(("https://", "http://")) else None


def catalogue(states: list) -> list[dict[str, str | None]]:
    """Selectable sensors from a list of HA states: IDs, names, units and device classes only, never readings.
    Firmware facts ride along so SmartAware can show every device's firmware and warn about updates: the device's
    software version (Home Assistant's device registry, sent by the integration) and, for update entities, the
    installed / latest version and whether Home Assistant says an update is available."""
    entities = []
    for item in states:
        if not isinstance(item, dict):
            continue
        entity_id = item.get("entity_id")
        if not isinstance(entity_id, str) or entity_id.split(".", 1)[0] not in DOMAINS:
            continue
        attributes = item.get("attributes")
        if not isinstance(attributes, dict):
            attributes = {}
        text = lambda k: attributes.get(k) if isinstance(attributes.get(k), str) else None  # noqa: E731
        row = {"entity_id": entity_id, "friendly_name": text("friendly_name"),
               "unit": text("unit_of_measurement"), "device_class": text("device_class")}
        if isinstance(item.get("device"), str):   # the integration adds the Home Assistant device name
            row["device"] = item["device"][:120]
        if _version(item.get("sw_version")):     # ... and the device's firmware as Home Assistant knows it
            row["sw_version"] = _version(item.get("sw_version"))
        for k in ("manufacturer", "model", "hw_version"):   # ... and what hardware it is (device registry)
            if _version(item.get(k)):
                row[k] = _version(item.get(k))
        if entity_id.startswith("update."):
            row["installed_version"] = _version(attributes.get("installed_version"))
            row["latest_version"] = _version(attributes.get("latest_version"))
            row["update_available"] = {"on": True, "off": False}.get(item.get("state"))   # unknown: not guessed
            row["release_summary"] = _words(attributes.get("release_summary"), 255)
            row["release_url"] = _link(attributes.get("release_url"))
            row["update_title"] = _words(attributes.get("title"), 120)
            ip = attributes.get("in_progress")
            row["in_progress"] = ip if isinstance(ip, bool) else (True if isinstance(ip, int) and not isinstance(ip, bool) else None)
            pct = attributes.get("update_percentage", ip if isinstance(ip, int) and not isinstance(ip, bool) else None)
            row["update_percentage"] = int(pct) if isinstance(pct, (int, float)) and not isinstance(pct, bool) and 0 <= pct <= 100 else None
        entities.append(row)
    return entities
