"""Config flow for NVR Playback: the user enters the NVR address and login."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.helpers.httpx_client import get_async_client

from .const import (
    CONF_USE_SSL,
    CONF_VERIFY_SSL,
    DEFAULT_PORT,
    DEFAULT_USE_SSL,
    DEFAULT_VERIFY_SSL,
    DOMAIN,
)
from .nvr import NvrAuthError, NvrClient, NvrError


def _schema(defaults: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_HOST, default=defaults.get(CONF_HOST, "")): str,
            vol.Required(CONF_PORT, default=defaults.get(CONF_PORT, DEFAULT_PORT)): int,
            vol.Required(CONF_USE_SSL, default=defaults.get(CONF_USE_SSL, DEFAULT_USE_SSL)): bool,
            vol.Required(CONF_VERIFY_SSL, default=defaults.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL)): bool,
            vol.Required(CONF_USERNAME, default=defaults.get(CONF_USERNAME, "")): str,
            vol.Required(CONF_PASSWORD): str,
        }
    )


class NvrPlaybackConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add an NVR."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            client = NvrClient(
                get_async_client(self.hass, verify_ssl=user_input[CONF_VERIFY_SSL]),
                user_input[CONF_HOST],
                user_input[CONF_PORT],
                user_input[CONF_USE_SSL],
                user_input[CONF_USERNAME],
                user_input[CONF_PASSWORD],
            )
            try:
                info = await client.device_info()
            except NvrAuthError:
                errors["base"] = "invalid_auth"
            except NvrError:
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(info.get("serialNumber") or user_input[CONF_HOST])
                self._abort_if_unique_id_configured()
                title = info.get("deviceName") or info.get("model") or user_input[CONF_HOST]
                return self.async_create_entry(title=title, data=user_input)
        return self.async_show_form(
            step_id="user", data_schema=_schema(user_input or {}), errors=errors
        )
