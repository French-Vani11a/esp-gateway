"""Pairing with SmartAware: trade the short code from the portal for the gateway's connection key."""
from __future__ import annotations

import asyncio
import os

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import INSECURE_ENV


class PairingError(Exception):
    """reason: invalid_code | gateway_disabled | too_many | cannot_connect (also the form's error key)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def server_ok(server: str) -> bool:
    return server.startswith("https://") or (server.startswith("http://") and os.environ.get(INSECURE_ENV) == "1")


async def async_pair(hass: HomeAssistant, server: str, code: str) -> dict:
    session = async_get_clientsession(hass)
    try:
        async with session.post(f"{server}/api/v1/gateway/v1/pair", json={"code": code},
                                headers={"User-Agent": "smartaware-ha"},
                                timeout=aiohttp.ClientTimeout(total=20)) as r:
            if r.status == 200:
                body = await r.json(content_type=None)
                if isinstance(body, dict) and body.get("token") and body.get("gateway_id"):
                    return body
                raise PairingError("cannot_connect")
            status = r.status
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        raise PairingError("cannot_connect") from None
    raise PairingError({400: "invalid_code", 422: "invalid_code", 409: "gateway_disabled", 429: "too_many"}
                       .get(status, "cannot_connect"))
