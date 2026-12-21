"""Development simulator. Data it produces belongs to devices flagged is_simulated in the
backend, which the UI labels SIMULATED. Geometry matches `app.cli seed-demo` (empty 2000 mm, full 300 mm)."""
import math
import os
import random
from datetime import datetime

from .base import Mapping, Sample

EMPTY_MM, FULL_MM = 2000.0, 300.0

# Simulated GPS: a cow grazing on a farm. Home is a field east of Harare unless SA_SIM_HOME="lat,lon" says otherwise;
# it wanders ~10 m per reading and is pulled back once it strays ~400 m (a paddock), so the demo looks real.
DEFAULT_HOME = (-17.8160, 31.1830)
PADDOCK_DEG = 0.0036  # ~400 m
STEP_DEG = 0.00009    # ~10 m


def _home() -> tuple[float, float]:
    raw = os.environ.get("SA_SIM_HOME", "")
    try:
        lat, lon = (float(x) for x in raw.split(","))
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            return lat, lon
    except ValueError:
        pass
    return DEFAULT_HOME


class SimulatedAdapter:
    name = "simulator"
    # (metric, name, unit, HA device_class)
    _SIMULATED_ENTITIES = (
        ("distance", "Distance", "mm", None),
        ("temperature", "Temperature", "°C", None),
        ("humidity", "Humidity", "%", None),
        ("latitude", "Latitude", "deg", None),
        ("longitude", "Longitude", "deg", None),
        ("co2", "CO2", "ppm", "carbon_dioxide"),
        ("voc_index", "VOC index", None, "aqi"),
        ("pm25", "PM2.5", "μg/m³", "pm25"),   # Greek mu, as Home Assistant reports it
    )

    def __init__(self, seed: int | None = None, fault_every: int = 0):
        self.rng = random.Random(seed)
        self.fault_every = fault_every  # every Nth cycle the distance sensor reports unavailable
        self.cycle = 0
        self.level_override: float | None = None
        self.gps_lat: float | None = None
        self.gps_long: float | None = None

    def discover_entities(self) -> list[dict[str, str | None]]:
        return [
            {"entity_id": f"sensor.simulated_{metric}", "friendly_name": f"Simulated {name}", "unit": unit, "device_class": dc}
            for metric, name, unit, dc in self._SIMULATED_ENTITIES
        ]

    def co2_ppm(self, now: datetime) -> float:
        """A room that fills up and gets aired: ~450 ppm outdoors baseline, peaks ~1800 ppm, ~100 min cycle,
        so a demo shows Good -> Poor -> Good and the default 'above 1500 ppm' alert fires and clears."""
        occupied = max(0.0, math.sin(now.timestamp() / 950.0)) ** 2
        return 450 + 1350 * occupied

    def level_pct(self, now: datetime) -> float:
        if self.level_override is not None:
            return self.level_override
        # slow drain/refill cycle, ~2 h period, 10..90 %
        return 50 + 40 * math.sin(now.timestamp() / 1145.0)

    def read(self, mappings: list[Mapping], now: datetime) -> list[Sample]:
        self.cycle += 1
        fault = self.fault_every and self.cycle % self.fault_every == 0
        random_lat = random_long = None
        if any(m.metric in ("latitude", "longitude") for m in mappings):
            home_lat, home_lon = _home()
            if self.gps_lat is None or self.gps_long is None:
                self.gps_lat = home_lat + self.rng.uniform(-PADDOCK_DEG, PADDOCK_DEG) / 2
                self.gps_long = home_lon + self.rng.uniform(-PADDOCK_DEG, PADDOCK_DEG) / 2
            # random walk, with a pull back towards home that grows as the cow nears the paddock edge
            pull_lat = (home_lat - self.gps_lat) / PADDOCK_DEG
            pull_lon = (home_lon - self.gps_long) / PADDOCK_DEG
            random_lat = self.gps_lat + self.rng.gauss(0, STEP_DEG) + STEP_DEG * pull_lat
            random_long = self.gps_long + self.rng.gauss(0, STEP_DEG) + STEP_DEG * pull_lon
            random_lat = max(-90.0, min(90.0, random_lat))
            random_long = (random_long + 180) % 360 - 180
            self.gps_lat, self.gps_long = random_lat, random_long
        out = []
        for m in mappings:
            if m.metric == "distance":
                if fault:
                    out.append(Sample(m.mapping_id, now, None, None, "unavailable"))
                    continue
                d = EMPTY_MM - (EMPTY_MM - FULL_MM) * self.level_pct(now) / 100 + self.rng.gauss(0, 2)
                out.append(Sample(m.mapping_id, now, round(d, 1), "mm", "good"))
            elif m.metric == "temperature":
                out.append(Sample(m.mapping_id, now, round(21 + 3 * math.sin(now.timestamp() / 3600) + self.rng.gauss(0, .1), 1), "°C", "good"))
            elif m.metric == "humidity":
                out.append(Sample(m.mapping_id, now, round(55 + 10 * math.sin(now.timestamp() / 5000) + self.rng.gauss(0, .3), 1), "%", "good"))
            elif m.metric == "co2":
                out.append(Sample(m.mapping_id, now, round(self.co2_ppm(now) + self.rng.gauss(0, 8)), "ppm", "good"))
            elif m.metric == "voc_index":  # follows occupancy loosely; Sensirion's index is 100 for "typical"
                out.append(Sample(m.mapping_id, now, round(90 + (self.co2_ppm(now) - 450) / 9 + self.rng.gauss(0, 4)), None, "good"))
            elif m.metric == "pm25":
                out.append(Sample(m.mapping_id, now, round(max(0.0, 9 + 6 * math.sin(now.timestamp() / 4100) + self.rng.gauss(0, 1)), 1), "μg/m³", "good"))
            elif m.metric == "latitude":
                assert random_lat is not None
                out.append(Sample(m.mapping_id, now, round(random_lat, 6), "deg", "good"))
            elif m.metric == "longitude":
                assert random_long is not None
                out.append(Sample(m.mapping_id, now, round(random_long, 6), "deg", "good"))
            else:
                out.append(Sample(m.mapping_id, now, None, None, "unknown"))
        return out
