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


@dataclass
class Sample:
    mapping_id: str
    observed_at: datetime  # tz-aware UTC
    value: float | None
    unit: str | None
    quality: str  # good | unavailable | unknown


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
