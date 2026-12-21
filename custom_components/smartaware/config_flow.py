"""Set up SmartAware by typing the pairing code from the portal; "pair again" when the key stops working."""
from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.data_entry_flow import section

from .api import PairingError, async_pair, server_ok
from .const import ADVANCED, CONF_CODE, CONF_GATEWAY_ID, CONF_GATEWAY_NAME, CONF_SERVER, CONF_TOKEN, DEFAULT_SERVER, DOMAIN


class SmartAwareConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def _pair(self, server: str, code: str, errors: dict[str, str]) -> dict | None:
        if not server_ok(server):
            errors["base"] = "https_required"  # the field sits in a collapsed section; say it at the top
            return None
        try:
            return await async_pair(self.hass, server, code.strip())
        except PairingError as e:
            errors["base"] = e.reason
            return None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            server = ((user_input.get(ADVANCED) or {}).get(CONF_SERVER) or DEFAULT_SERVER).strip().rstrip("/")
            res = await self._pair(server, user_input[CONF_CODE], errors)
            if res:
                await self.async_set_unique_id(str(res["gateway_id"]))
                # the same gateway paired again (e.g. reinstall): keep one entry, with the new key
                self._abort_if_unique_id_configured(updates={CONF_TOKEN: res["token"], CONF_SERVER: server})
                return self.async_create_entry(title=res.get("gateway_name") or "SmartAware", data={
                    CONF_SERVER: server, CONF_TOKEN: res["token"], CONF_GATEWAY_ID: str(res["gateway_id"]),
                    CONF_GATEWAY_NAME: res.get("gateway_name")})
        # the server address is tucked away in a collapsed "Advanced" section: clients never need it
        schema = vol.Schema({
            vol.Required(CONF_CODE): str,
            vol.Required(ADVANCED): section(vol.Schema({vol.Optional(CONF_SERVER, default=DEFAULT_SERVER): str}),
                                            {"collapsed": True}),
        })
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            res = await self._pair(entry.data[CONF_SERVER], user_input[CONF_CODE], errors)
            if res:
                if str(res["gateway_id"]) != entry.unique_id:
                    errors["base"] = "other_gateway"
                else:
                    return self.async_update_reload_and_abort(entry, data_updates={CONF_TOKEN: res["token"]})
        return self.async_show_form(step_id="reauth_confirm", data_schema=vol.Schema({vol.Required(CONF_CODE): str}),
                                    errors=errors, description_placeholders={"name": entry.title})
