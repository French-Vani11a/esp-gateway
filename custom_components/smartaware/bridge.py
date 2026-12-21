"""Runs the SmartAware gateway inside Home Assistant.

The gateway core (sa_gateway: buffer, uploads with retry, heartbeats, the sensor list, "refresh now") is the
same code as the stand-alone gateway, in its own thread so it never slows Home Assistant down. It reads
sensor states through StatesAdapter, which asks Home Assistant's event loop for them, so no access token is
needed. Only read: nothing is switched or changed in Home Assistant. Readings wait in a small database in
.storage while the internet is down and are sent later with their original times.
"""
from __future__ import annotations

import logging
import threading

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.util.async_ import run_callback_threadsafe

from .const import CONF_SERVER, CONF_TOKEN
from .sa_gateway.adapters.states import StatesAdapter
from .sa_gateway.agent import Agent
from .sa_gateway.buffer import Buffer
from .sa_gateway.client import BackendClient

log = logging.getLogger(__name__)
BUFFER_MAX_ROWS = 200_000
KEEP = ("friendly_name", "unit_of_measurement", "device_class")


def buffer_path(hass: HomeAssistant, entry: ConfigEntry) -> str:
    return hass.config.path(".storage", f"smartaware_{entry.entry_id}.db")


class Bridge:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass, self.entry = hass, entry
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        self._reauth_asked = False

    # runs in the gateway thread; the actual reading happens on Home Assistant's loop
    def _fetch(self, ids: list[str] | None) -> list[dict]:
        def grab() -> list[dict]:
            states = self.hass.states.async_all("sensor") if ids is None else [
                s for s in (self.hass.states.get(i) for i in ids) if s is not None]
            return [{"entity_id": s.entity_id, "state": s.state,
                     "attributes": {k: s.attributes[k] for k in KEEP if k in s.attributes}} for s in states]
        return run_callback_threadsafe(self.hass.loop, grab).result(timeout=15)

    def _run(self) -> None:
        buf = Buffer(buffer_path(self.hass, self.entry), BUFFER_MAX_ROWS)
        agent = Agent(buf, StatesAdapter(self._fetch), BackendClient(self.entry.data[CONF_SERVER], self.entry.data[CONF_TOKEN]))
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
        self.thread = threading.Thread(target=self._run, name="smartaware-gateway", daemon=True)
        self.thread.start()

    async def async_stop(self, *_args) -> None:
        self.stop.set()
        if self.thread is not None:
            await self.hass.async_add_executor_job(self.thread.join, 20)
