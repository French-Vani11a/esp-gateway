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
from .adapters.base import AdapterError, Mapping, Sample, SourceAdapter, check_service
from .buffer import Buffer
from .client import BackendClient, BackendError

log = logging.getLogger("sa.agent")
BATCH = 500
CONFIG_REFRESH_S = 300
ENTITY_CATALOG_REFRESH_S = 300
CATALOGUE_FAST_S = 15        # while a firmware install is under way
CATALOGUE_WATCH_S = 600
DEFAULT_CFG = {"collection_interval_s": 30, "upload_interval_s": 60, "heartbeat_interval_s": 60, "mappings": []}
KEEPALIVE_S = 300      # "change" readings are sent again after this long even when nothing changed
SLOW_S = 300           # "slow" readings (gate controller health) at most this often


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
        self.catalogue_watch_until = t      # after a firmware install: send the entity list often (progress, version)
        self.next_refresh_poll = t
        self.last_refresh_seen: str | None = None
        self.refresh_polled = False         # has the first refresh poll answered yet?
        self.fails = 0                    # consecutive upload failures
        self.batch = BATCH
        self.ha_status, self.ha_error = "ok", None
        self.backend_error: str | None = None
        self.auth_rejected = False        # the server refused our key (it was revoked or replaced)
        self.rejected_total = 0
        self.next_fast = t
        self.last_sent: dict[str, tuple] = {}   # mapping_id -> (value, text, quality, observed_at) last buffered
        self.commands_done: set[str] = set()     # command ids already carried out (never twice)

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

    def _mappings(self) -> list[Mapping]:
        return [Mapping(m["mapping_id"], m["entity_id"], m["metric"], m.get("kind", "number"), m.get("report", "always"))
                for m in self.cfg.get("mappings", [])]

    def _fast_s(self) -> int | None:
        """Gate controllers: the server asks for a short poll (commands, gate movement, remote presses)."""
        v = self.cfg.get("poll_interval_s")
        return max(1, int(v)) if v else None

    def _read(self, mappings: list[Mapping], now: datetime) -> list[Sample] | None:
        try:
            samples = self.adapter.read(mappings, now)
        except AdapterError as e:
            if (self.ha_status, self.ha_error) != (e.kind, str(e)):
                log.error("source failure (%s): %s", e.kind, e)
            self.ha_status, self.ha_error = e.kind, str(e)
            return None
        if self.ha_status != "ok":
            log.info("source recovered")
        self.ha_status, self.ha_error = "ok", None
        return samples

    def _keep(self, samples: list[Sample], modes: dict[str, str], now: datetime, force: bool = False) -> int:
        """Buffer what should be sent: everything for "always", changes (+ keepalive) for "change", and "slow" ones
        every few minutes. Returns how many changed "change" readings were buffered."""
        rows, changed = [], 0
        for s in samples:
            mode = modes.get(s.mapping_id, "always")
            key = (s.value, s.text, s.quality)
            last = self.last_sent.get(s.mapping_id)
            if mode == "change" and not force:
                if last and last[:3] == key and (now - last[3]).total_seconds() < KEEPALIVE_S:
                    continue
                if not last or last[:3] != key:
                    changed += 1
            elif mode == "slow" and not force and last and (now - last[3]).total_seconds() < SLOW_S:
                continue
            self.last_sent[s.mapping_id] = (*key, now)
            row = {"mapping_id": s.mapping_id, "observed_at": s.observed_at.isoformat(), "value": s.value, "unit": s.unit,
                   "quality": s.quality, "dedup_key": dedup_key(s.mapping_id, s.observed_at)}
            if s.text is not None:
                row["text"] = s.text
            rows.append(row)
        if rows:
            self.buf.add(rows)
        return changed

    def collect(self, now: datetime, force: bool = False) -> None:
        self.next_collect = now + self._iv("collection_interval_s")
        fast = self._fast_s() is not None
        mappings = [m for m in self._mappings() if m.report != "never" and not (fast and m.report == "change")]
        if not mappings:
            return
        samples = self._read(mappings, now)
        if samples is not None:
            self._keep(samples, {m.mapping_id: m.report for m in mappings}, now, force)

    def fast_collect(self, now: datetime, force: bool = False) -> None:
        """Gate position, zones and remotes: read every couple of seconds, send only what changed, and upload at once
        when something did, so the portal and the alerts follow the gate closely."""
        fast = self._fast_s()
        self.next_fast = now + timedelta(seconds=fast or 30)
        mappings = [m for m in self._mappings() if m.report == "change"]
        if not fast or not mappings:
            return
        modes = {m.mapping_id: "change" for m in mappings}
        changed = 0
        drain = getattr(self.adapter, "drain_changes", None)
        if drain:   # the integration hears every change from Home Assistant, even a press shorter than the poll
            changed += self._keep(drain(mappings), modes, now)
        samples = self._read(mappings, now)
        if samples is not None:
            changed += self._keep(samples, modes, now, force)
        if changed:
            self.upload(now)

    def run_commands(self, commands: list[dict], now: datetime) -> None:
        """Carry out gate commands from the server: only for entities this gateway was given, only allowed services,
        only before they expire, each once. The answer goes back to the server."""
        execute = getattr(self.adapter, "execute", None)
        known = {m.entity_id for m in self._mappings()}
        for c in commands:
            cid = str(c.get("id"))
            if cid in self.commands_done:
                continue
            self.commands_done.add(cid)
            entity, service, data = c.get("entity_id", ""), c.get("service", ""), c.get("data") or {}
            why = None
            if execute is None:
                why = "this gateway cannot operate devices"
            elif entity not in known:
                why = "not one of this gateway's linked entities"
            elif not isinstance(data, dict):
                why = "unexpected data"
            elif (c.get("expires_in") or 0) <= 0:
                why = "too late: the request expired"
            else:
                why = check_service(service, entity, data)
            ok = why is None
            if ok:
                try:
                    execute(service, entity, data)
                    log.info("command %s: %s on %s done", cid, service, entity)
                    if service == "update.install":
                        self.catalogue_watch_until = now + timedelta(seconds=CATALOGUE_WATCH_S)
                        self.next_entity_catalog = now + timedelta(seconds=2)
                except AdapterError as e:
                    ok, why = False, str(e)
            if not ok:
                log.warning("command %s refused or failed: %s", cid, why)
            try:
                self.client.post_command_result(cid, ok, None if ok else why)
            except BackendError as e:
                self._note_backend(e)
        if len(self.commands_done) > 1000:
            self.commands_done = set(list(self.commands_done)[-200:])
        if commands:
            self.next_fast = now   # show the result (gate moving, setting changed) straight away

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
        self.next_entity_catalog = now + timedelta(seconds=CATALOGUE_FAST_S if now < self.catalogue_watch_until
                                                   else ENTITY_CATALOG_REFRESH_S)

    def check_refresh_request(self, now: datetime) -> None:
        """Poll for a UI 'refresh now' request; if new, collect, upload and heartbeat immediately."""
        self.next_refresh_poll = now + timedelta(seconds=self._fast_s() or self.min_interval)
        try:
            answer = self.client.get_refresh_request()
        except BackendError as e:
            self._note_backend(e)
            return
        requested = answer.get("requested_at")
        if answer.get("commands"):
            self.run_commands(answer["commands"], now)
        if not self.refresh_polled:             # first answer after start: remember it, don't act on an old request
            self.refresh_polled = True          # (also when there was none, so the first real click counts)
            self.last_refresh_seen = requested
            return
        if not requested or requested == self.last_refresh_seen:
            return
        self.last_refresh_seen = requested
        log.info("refresh requested from UI")
        self.refresh_config(now)                # pick up devices/sensors added since the last config read
        self.collect(now, force=True)
        self.fast_collect(now, force=True)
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
        if now >= self.next_fast:
            self.fast_collect(now)
        if now >= self.next_upload:
            self.upload(now)
        if now >= self.next_heartbeat:
            self.heartbeat(now)
        if now >= self.next_entity_catalog:
            self.refresh_entity_catalog(now)

