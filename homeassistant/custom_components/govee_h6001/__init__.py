"""Govee H6001 Bluetooth bulb."""

from __future__ import annotations

from homeassistant.const import CONF_ADDRESS, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant

from .lamp import Lamp, LampConfigEntry

PLATFORMS = [Platform.LIGHT]


async def async_setup_entry(hass: HomeAssistant, entry: LampConfigEntry) -> bool:
    """Set up a bulb. It is contacted at the first command, not here."""
    lamp = entry.runtime_data = Lamp(hass, entry.data[CONF_ADDRESS], entry.title)

    async def _async_stop(_event: Event) -> None:
        await lamp.async_stop()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop)
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: LampConfigEntry) -> bool:
    """Remove a bulb."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.async_stop()
    return unloaded
