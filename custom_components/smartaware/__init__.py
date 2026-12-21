"""SmartAware: send sensor readings from Home Assistant to SmartAware (set up with a pairing code)."""
from __future__ import annotations

import os

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant

from .bridge import Bridge, buffer_path


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    bridge = Bridge(hass, entry)
    bridge.start()
    entry.runtime_data = bridge
    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, bridge.async_stop))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    await entry.runtime_data.async_stop()
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Removing the integration also removes its waiting readings."""
    path = buffer_path(hass, entry)

    def remove() -> None:
        for p in (path, path + "-wal", path + "-shm"):
            if os.path.exists(p):
                os.remove(p)
    await hass.async_add_executor_job(remove)
