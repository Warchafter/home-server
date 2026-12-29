"""Setup of bulbs that Home Assistant hears over Bluetooth."""

from __future__ import annotations

from typing import Any

from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_ADDRESS
import voluptuous as vol

DOMAIN = "govee_h6001"
NAME_PREFIX = "Govee_H6001_"


def _title(address: str) -> str:
    return f"Govee H6001 {address.replace(':', '')[-4:]}"


class H6001ConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add one bulb."""

    VERSION = 1
    _address: str

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Offer a bulb that was just heard."""
        self._address = discovery_info.address
        await self.async_set_unique_id(self._address)
        self._abort_if_unique_id_configured()
        self.context["title_placeholders"] = {"name": _title(self._address)}
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask before adding it."""
        if user_input is not None:
            return self._create(self._address)
        self._set_confirm_only()
        return self.async_show_form(
            step_id="confirm",
            description_placeholders={
                "name": _title(self._address),
                "address": self._address,
            },
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick from the bulbs in range."""
        if user_input is not None:
            address = user_input[CONF_ADDRESS]
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            return self._create(address)
        known = self._async_current_ids(include_ignore=False)
        found = {
            info.address: f"{_title(info.address)} ({info.address})"
            for info in async_discovered_service_info(self.hass, connectable=True)
            if (info.name or "").startswith(NAME_PREFIX) and info.address not in known
        }
        if not found:
            return self.async_abort(reason="no_devices_found")
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_ADDRESS): vol.In(found)}),
        )

    def _create(self, address: str) -> ConfigFlowResult:
        return self.async_create_entry(
            title=_title(address), data={CONF_ADDRESS: address}
        )
