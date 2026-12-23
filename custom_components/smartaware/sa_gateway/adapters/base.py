"""Source adapter interface. Home Assistant is the only real adapter for the MVP; a direct
ESPHome-native-API or MQTT adapter would implement the same two members."""
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass
class Mapping:
    mapping_id: str
    entity_id: str
    metric: str
    kind: str = "number"        # number | binary (on/off -> 1/0) | text (words) | control (a button: never read)
    report: str = "always"      # always | change (on change + keepalive) | slow (every few minutes) | never


@dataclass
class Sample:
    mapping_id: str
    observed_at: datetime  # tz-aware UTC
    value: float | None
    unit: str | None
    quality: str  # good | unavailable | unknown
    text: str | None = None  # for kind "text": the word or string Home Assistant shows


class AdapterError(Exception):
    """The *source system* failed (distinct from a sensor reporting unavailable).
    kind: unreachable | auth_failed | error"""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


class SourceAdapter(Protocol):
    name: str

    def read(self, mappings: list[Mapping], now: datetime) -> list[Sample]:
        """Return one Sample per mapping. Per-entity problems become quality=unavailable/unknown;
        source-level problems raise AdapterError."""
        ...

    def discover_entities(self) -> list[dict[str, str | None]]:
        """Return sanitized selectable sensor metadata; never include sensor states."""
        ...

    # Optional (gate controllers): carry out one Home Assistant service call, e.g. ("button.press", "button.x", {}).
    # Raises AdapterError when Home Assistant refuses or cannot be reached.
    # def execute(self, service: str, entity_id: str, data: dict) -> None: ...
    # Optional: changes Home Assistant reported since the last call, as Samples with their own times (integration).
    # def drain_changes(self, mappings: list[Mapping]) -> list[Sample]: ...


# Home Assistant services a gateway may call, by entity domain. Anything else is refused, whatever the server asks.
ALLOWED_SERVICES = {"button": {"button.press"}, "switch": {"switch.turn_on", "switch.turn_off"},
                    "select": {"select.select_option"}, "number": {"number.set_value"}, "text": {"text.set_value"},
                    "update": {"update.install"}}
ALLOWED_DATA = {"select.select_option": {"option"}, "number.set_value": {"value"}, "text.set_value": {"value"}}


def check_service(service: str, entity_id: str, data: dict) -> str | None:
    """None when allowed, else why not."""
    domain = entity_id.split(".", 1)[0]
    if service not in ALLOWED_SERVICES.get(domain, set()):
        return f"{service} is not allowed for {domain} entities"
    if set(data) - ALLOWED_DATA.get(service, set()):
        return "unexpected data for this service"
    return None


def state_to_sample(m: Mapping, body: dict, now: datetime) -> Sample:
    """One Home Assistant state -> a Sample, by the mapping's kind. Missing/odd states are never turned into numbers."""
    import math
    state = body.get("state")
    unit = (body.get("attributes") or {}).get("unit_of_measurement")
    if state == "unavailable":
        return Sample(m.mapping_id, now, None, None, "unavailable")
    if state in ("unknown", None, ""):
        return Sample(m.mapping_id, now, None, None, "unknown")
    if m.kind == "binary":
        v = {"on": 1.0, "off": 0.0}.get(str(state).lower())
        return Sample(m.mapping_id, now, v, None, "good" if v is not None else "unknown")
    if m.kind == "text":
        return Sample(m.mapping_id, now, None, None, "good", text=str(state)[:120])
    try:
        v = float(state)
    except (TypeError, ValueError):
        return Sample(m.mapping_id, now, None, None, "unknown")  # non-numeric state for a numeric metric
    if not math.isfinite(v):
        return Sample(m.mapping_id, now, None, None, "unknown")
    return Sample(m.mapping_id, now, v, unit, "good")
