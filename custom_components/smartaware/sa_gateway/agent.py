"""Gateway agent core: collect -> buffer -> upload (with backoff) + heartbeat.

Failure domains are kept distinct:
  * sensor unavailable      -> a reading with quality=unavailable/unknown is still recorded
  * Home Assistant failure  -> AdapterError; ha_status != ok in the heartbeat; no fake readings
  * internet/server failure -> BackendError on upload/heartbeat; readings stay in the local buffer
                               and are uploaded later with their ORIGINAL observation time
"""
import hashlib
import json
import logging
import random
from datetime import datetime, timedelta, timezone

from . import __version__
from .adapters.base import AdapterError, Mapping, SourceAdapter
from .buffer import Buffer
from .client import BackendClient, BackendError

log = logging.getLogger("sa.agent")
BATCH = 500
CONFIG_REFRESH_S = 300
ENTITY_CATALOG_REFRESH_S = 300
DEFAULT_CFG = {"collection_interval_s": 30, "upload_interval_s": 60, "heartbeat_interval_s": 60, "mappings": []}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def dedup_key(mapping_id: str, observed_at: datetime) -> str:
    """Stable identity: the same (mapping, observation instant) always yields the same key,
    so a retried/replayed upload is recognised by the server."""
    return hashlib.sha256(f"{mapping_id}|{observed_at.isoformat()}".encode()).hexdigest()[:32]


class Agent:
    def __init__(self, buffer: Buffer, adapter: SourceAdapter, client: BackendClient, *, min_interval_s: int = 5,
                 clock=utcnow, rng: random.Random | None = None):
        self.buf, self.adapter, self.client, self.clock = buffer, adapter, client, clock
        self.min_interval = min_interval_s
        self.rng = rng or random.Random()
        cached = buffer.get_meta("config")
        self.cfg: dict = json.loads(cached) if cached else dict(DEFAULT_CFG)
        self.have_cfg = bool(cached)
        t = clock()
        self.next_collect = self.next_upload = self.next_heartbeat = self.next_config = t
        self.next_entity_catalog = t
        self.next_refresh_poll = t
        self.last_refresh_seen: str | None = None
        self.refresh_polled = False         # has the first refresh poll answered yet?
        self.fails = 0                    # consecutive upload failures
        self.batch = BATCH
        self.ha_status, self.ha_error = "ok", None
        self.backend_error: str | None = None
        self.auth_rejected = False        # the server refused our key (it was revoked or replaced)
        self.rejected_total = 0

    # -- helpers -------------------------------------------------------------------------------
    def _iv(self, key: str) -> timedelta:
        return timedelta(seconds=max(self.min_interval, int(self.cfg.get(key, DEFAULT_CFG[key]))))

    def _backoff(self) -> timedelta:
        return timedelta(seconds=min(300, 5 * 2 ** (self.fails - 1)) * self.rng.uniform(0.8, 1.2))

    # -- steps ---------------------------------------------------------------------------------
    def refresh_config(self, now: datetime) -> None:
        try:
            self.cfg = self.client.get_config()
            self.buf.set_meta("config", json.dumps(self.cfg))
            self.have_cfg = True
            self.next_config = now + timedelta(seconds=CONFIG_REFRESH_S)
        except BackendError as e:
            self._note_backend(e)
            self.next_config = now + timedelta(seconds=30 if not self.have_cfg else CONFIG_REFRESH_S)

    def collect(self, now: datetime) -> None:
        self.next_collect = now + self._iv("collection_interval_s")
        mappings = [Mapping(m["mapping_id"], m["entity_id"], m["metric"]) for m in self.cfg.get("mappings", [])]
        if not mappings:
            return
        try:
            samples = self.adapter.read(mappings, now)
        except AdapterError as e:
            if (self.ha_status, self.ha_error) != (e.kind, str(e)):
                log.error("source failure (%s): %s", e.kind, e)
            self.ha_status, self.ha_error = e.kind, str(e)
            return
        if self.ha_status != "ok":
            log.info("source recovered")
        self.ha_status, self.ha_error = "ok", None
        self.buf.add([{
            "mapping_id": s.mapping_id, "observed_at": s.observed_at.isoformat(), "value": s.value, "unit": s.unit,
            "quality": s.quality, "dedup_key": dedup_key(s.mapping_id, s.observed_at)} for s in samples])

    def upload(self, now: datetime) -> None:
        self.next_upload = now + self._iv("upload_interval_s")
        for _ in range(20):  # bounded work per tick
            rows = self.buf.peek(self.batch)
            if not rows:
                self.fails = 0
                return
            try:
                res = self.client.post_readings([r for _, r in rows])
            except BackendError as e:
                self._on_upload_error(e, rows, now)
                return
            self.fails, self.backend_error = 0, None
            n_rej = len(res.get("rejected", []))
            if n_rej:
                self.rejected_total += n_rej
                log.warning("server permanently rejected %d readings: %s", n_rej,
                            sorted({r["reason"] for r in res["rejected"]}))
                self.next_config = now  # mapping likely changed; refetch
            self.buf.delete([i for i, _ in rows])  # accepted + duplicates + rejected are all final
            if len(rows) < self.batch:
                return

    def _on_upload_error(self, e: BackendError, rows, now: datetime) -> None:
        if e.kind == "too_large" or (e.kind == "rejected" and len(rows) > 1):
            self.batch = max(1, len(rows) // 2)       # bisect to isolate a poison row
            self.next_upload = now
            return
        if e.kind == "rejected":                       # single row the server will never accept
            log.error("dropping unacceptable reading (HTTP %s)", e.status)
            self.buf.delete([i for i, _ in rows])
            self.rejected_total += 1
            self.batch = BATCH
            self.next_upload = now
            return
        self.fails += 1
        self._note_backend(e)
        self.next_upload = now + self._backoff()
        log.warning("upload failed (%s); %d buffered; retry in %.0fs", e.kind, self.buf.depth(),
                    (self.next_upload - now).total_seconds())

    def _note_backend(self, e: BackendError) -> None:
        self.auth_rejected = e.kind == "auth"
        self.backend_error = {"network": "internet/backend unreachable", "server": str(e),
                              "auth": "gateway credential rejected by backend"}.get(e.kind, str(e))

    def heartbeat(self, now: datetime) -> None:
        self.next_heartbeat = now + self._iv("heartbeat_interval_s")
        err = self.ha_error if self.ha_status != "ok" else self.backend_error
        try:
            self.client.post_heartbeat({
                "agent_version": __version__, "adapter": self.adapter.name, "ha_status": self.ha_status,
                "last_error": (err or None) and err[:500], "buffer_depth": self.buf.depth(),
                "dropped_count": self.buf.dropped_total})
            self.auth_rejected = False
            if self.ha_status == "ok":
                self.backend_error = None
        except BackendError as e:
            self._note_backend(e)
            log.warning("heartbeat failed (%s)", e.kind)

    def refresh_entity_catalog(self, now: datetime) -> None:
        """Periodically fetch selectable entities and push sanitized metadata to backend."""
        try:
            entities = self.adapter.discover_entities()
            res = self.client.push_entity_catalogue(entities)
            if res.get("ok"):
                log.info("pushed %d HA entities to backend", len(entities))
        except (AdapterError, BackendError) as e:
            log.warning("entity catalogue push failed: %s", e)
        self.next_entity_catalog = now + timedelta(seconds=ENTITY_CATALOG_REFRESH_S)

    def check_refresh_request(self, now: datetime) -> None:
        """Poll for a UI 'refresh now' request; if new, collect, upload and heartbeat immediately."""
        self.next_refresh_poll = now + timedelta(seconds=self.min_interval)
        try:
            requested = self.client.get_refresh_request().get("requested_at")
        except BackendError as e:
            self._note_backend(e)
            return
        if not self.refresh_polled:             # first answer after start: remember it, don't act on an old request
            self.refresh_polled = True          # (also when there was none, so the first real click counts)
            self.last_refresh_seen = requested
            return
        if not requested or requested == self.last_refresh_seen:
            return
        self.last_refresh_seen = requested
        log.info("refresh requested from UI")
        self.refresh_config(now)                # pick up devices/sensors added since the last config read
        self.collect(now)
        self.upload(now)
        self.heartbeat(now)

    def tick(self) -> None:
        now = self.clock()
        if now >= self.next_refresh_poll:
            self.check_refresh_request(now)
        if now >= self.next_config:
            self.refresh_config(now)
        if now >= self.next_collect:
            self.collect(now)
        if now >= self.next_upload:
            self.upload(now)
        if now >= self.next_heartbeat:
            self.heartbeat(now)
        if now >= self.next_entity_catalog:
            self.refresh_entity_catalog(now)

