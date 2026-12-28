"""Runs the SmartAware gateway inside Home Assistant.

The gateway core (sa_gateway: buffer, uploads with retry, heartbeats, the sensor list, "refresh now") is the
same code as the stand-alone gateway, in its own thread so it never slows Home Assistant down. It reads
sensor states through StatesAdapter, which asks Home Assistant's event loop for them, so no access token is
needed. Readings wait in a small database in .storage while the internet is down and are sent later with their
original times.

Gate controllers (SmartAware SA-200): when someone uses the gate in SmartAware, the server hands this gateway a
command for one of the entities linked to that gate; it is carried out here with a normal Home Assistant service
call (button press, switch, number, select, text, firmware update only; anything else is refused). Nothing else is
ever switched or changed. Every change of a gate's on/off entities is passed on straight away.
"""
from __future__ import annotations

import asyncio
import logging
import threading
from datetime import timezone

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util.async_ import run_callback_threadsafe

from .const import CONF_SERVER, CONF_TOKEN
from .sa_gateway.adapters.homeassistant import DOMAINS
from .sa_gateway.adapters.states import StatesAdapter
from .sa_gateway.agent import Agent
from .sa_gateway.buffer import Buffer
from .sa_gateway.client import BackendClient

log = logging.getLogger(__name__)
BUFFER_MAX_ROWS = 200_000
KEEP = ("friendly_name", "unit_of_measurement", "device_class")


def _plain(state) -> dict:
    return {"entity_id": state.entity_id, "state": state.state,
            "attributes": {k: state.attributes[k] for k in KEEP if k in state.attributes}}


def buffer_path(hass: HomeAssistant, entry: ConfigEntry) -> str:
    return hass.config.path(".storage", f"smartaware_{entry.entry_id}.db")


class Bridge:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass, self.entry = hass, entry
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        self._reauth_asked = False
        self.adapter = StatesAdapter(self._fetch, self._call)
        self._unlisten = None

    # runs in the gateway thread; the actual reading happens on Home Assistant's loop
    def _fetch(self, ids: list[str] | None) -> list[dict]:
        def grab() -> list[dict]:
            if ids is not None:
                return [_plain(s) for s in (self.hass.states.get(i) for i in ids) if s is not None]
            ents, devs = er.async_get(self.hass), dr.async_get(self.hass)
            out = []
            for s in self.hass.states.async_all(list(DOMAINS)):
                row = _plain(s)
                ent = ents.async_get(s.entity_id)
                dev = devs.async_get(ent.device_id) if ent and ent.device_id else None
                if dev is not None:   # the device name helps people pick the right gate's entities
                    row["device"] = dev.name_by_user or dev.name
                    if isinstance(dev.sw_version, str):   # the device's firmware, shown on every device's page
                        row["sw_version"] = dev.sw_version
                    for k in ("manufacturer", "model", "hw_version"):   # what hardware it is
                        if isinstance(getattr(dev, k, None), str):
                            row[k] = getattr(dev, k)
                if s.domain == "update":   # versions, release notes and progress for "firmware update available"
                    row["attributes"] |= {k: s.attributes[k] for k in ("installed_version", "latest_version", "release_summary",
                                                                       "release_url", "title", "in_progress", "update_percentage")
                                          if k in s.attributes}
                out.append(row)
            return out
        return run_callback_threadsafe(self.hass.loop, grab).result(timeout=15)

    def _call(self, service: str, entity_id: str, data: dict) -> None:
        domain, name = service.split(".", 1)
        fut = asyncio.run_coroutine_threadsafe(
            self.hass.services.async_call(domain, name, {"entity_id": entity_id, **data}, blocking=True), self.hass.loop)
        fut.result(timeout=15)

    @callback
    def _changed(self, event: Event) -> None:
        eid = event.data.get("entity_id")
        new = event.data.get("new_state")
        if new is None or eid not in self.adapter.watched:
            return
        self.adapter.record(eid, _plain(new), new.last_changed.astimezone(timezone.utc))

    def _run(self) -> None:
        buf = Buffer(buffer_path(self.hass, self.entry), BUFFER_MAX_ROWS)
        agent = Agent(buf, self.adapter, BackendClient(self.entry.data[CONF_SERVER], self.entry.data[CONF_TOKEN]))
        log.info("SmartAware gateway started")
        while not self.stop.is_set():
            try:
                agent.tick()
            except Exception:  # noqa: BLE001 - never die; the next tick tries again
                log.exception("unexpected error")
            if agent.auth_rejected and not self._reauth_asked:
                # the key was replaced or revoked in SmartAware: Home Assistant shows "Reconfigure" to pair again
                self._reauth_asked = True
                log.warning("SmartAware no longer accepts this gateway's connection; pair it again")
                self.hass.loop.call_soon_threadsafe(self.entry.async_start_reauth, self.hass)
            self.stop.wait(1.0)
        log.info("SmartAware gateway stopped")

    def start(self) -> None:
        self._unlisten = self.hass.bus.async_listen(EVENT_STATE_CHANGED, self._changed)
        self.thread = threading.Thread(target=self._run, name="smartaware-gateway", daemon=True)
        self.thread.start()

    async def async_stop(self, *_args) -> None:
        if self._unlisten is not None:
            self._unlisten()
            self._unlisten = None
        self.stop.set()
        if self.thread is not None:
            await self.hass.async_add_executor_job(self.thread.join, 20)
