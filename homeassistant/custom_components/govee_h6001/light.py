"""The bulb as a Home Assistant light."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_RGB_COLOR,
    ColorMode,
    LightEntity,
)
from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoredExtraData, RestoreEntity
from homeassistant.util.color import color_temperature_to_rgb

from . import protocol
from .lamp import Lamp, LampConfigEntry, LampError

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LampConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the light."""
    async_add_entities([H6001Light(entry.runtime_data)])


class H6001Light(LightEntity, RestoreEntity):
    """An H6001 bulb. Shows the last known state while not connected."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = False
    _attr_supported_color_modes = {ColorMode.RGB, ColorMode.COLOR_TEMP}
    _attr_min_color_temp_kelvin = protocol.MIN_KELVIN
    _attr_max_color_temp_kelvin = protocol.MAX_KELVIN

    def __init__(self, lamp: Lamp) -> None:
        """Initialize the light."""
        self._lamp = lamp
        self._attr_unique_id = lamp.address
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_BLUETOOTH, lamp.address)},
            manufacturer="Govee",
            model="H6001",
            name=lamp.name,
        )

    @property
    def is_on(self) -> bool | None:
        """Return whether the bulb is on."""
        return self._lamp.state.on

    @property
    def brightness(self) -> int | None:
        """Return the brightness, 0-255."""
        percent = self._lamp.state.percent
        return None if percent is None else round(percent * 255 / 100)

    @property
    def color_mode(self) -> ColorMode:
        """Return whether the bulb shows white or a colour."""
        return ColorMode.COLOR_TEMP if self._lamp.state.kelvin else ColorMode.RGB

    @property
    def rgb_color(self) -> tuple[int, int, int] | None:
        """Return the colour."""
        return self._lamp.state.rgb

    @property
    def color_temp_kelvin(self) -> int | None:
        """Return the shade of white."""
        return self._lamp.state.kelvin

    @property
    def extra_restore_state_data(self) -> RestoredExtraData:
        """Remember the look across restarts, also while the light is off."""
        state = self._lamp.state
        return RestoredExtraData(
            {
                "percent": state.percent,
                "rgb": list(state.rgb) if state.rgb else None,
                "kelvin": state.kelvin,
            }
        )

    async def async_added_to_hass(self) -> None:
        """Bring back the last known state and follow the bulb."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        last_extra = await self.async_get_last_extra_data()
        if last_state is not None and last_extra is not None:
            data = last_extra.as_dict()
            self._lamp.state = protocol.State(
                on=last_state.state == STATE_ON,
                percent=data.get("percent"),
                rgb=tuple(data["rgb"]) if data.get("rgb") else None,
                kelvin=data.get("kelvin"),
            )
        self._lamp.on_change = self.async_write_ha_state

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on, with a colour, white or brightness if given."""
        # Power is always sent: the wall switch or the app may have changed it.
        messages = [protocol.power(True)]
        if ATTR_COLOR_TEMP_KELVIN in kwargs:
            kelvin = kwargs[ATTR_COLOR_TEMP_KELVIN]
            red, green, blue = color_temperature_to_rgb(kelvin)
            messages.append(
                protocol.white(kelvin, (round(red), round(green), round(blue)))
            )
        elif ATTR_RGB_COLOR in kwargs:
            messages.append(protocol.color(*kwargs[ATTR_RGB_COLOR]))
        if ATTR_BRIGHTNESS in kwargs:
            messages.append(protocol.brightness(round(kwargs[ATTR_BRIGHTNESS] / 2.55)))
        await self._async_send(messages)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off."""
        await self._async_send([protocol.power(False)])

    async def _async_send(self, messages: list[bytes]) -> None:
        try:
            # Ending with the status requests makes the shown state the real one.
            await self._lamp.async_send([*messages, *protocol.STATUS_REQUESTS])
        except LampError as err:
            raise HomeAssistantError(f"Could not reach {self._lamp.name}: {err}") from err
        self.async_write_ha_state()
