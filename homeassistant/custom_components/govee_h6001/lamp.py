"""Bluetooth connection to one H6001 bulb."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from contextlib import suppress
import logging

from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection
from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback

from . import protocol

_LOGGER = logging.getLogger(__name__)

type LampConfigEntry = ConfigEntry[Lamp]

WRITE_CHAR = "00010203-0405-0607-0809-0a0b0c0d2b11"
NOTIFY_CHAR = "00010203-0405-0607-0809-0a0b0c0d2b10"

ANSWER_TIMEOUT = 3
# The bulb hangs up within about 10 seconds of silence.
NUDGE_SECONDS = 3
# Let go after this long without a command. The server's Bluetooth is weak in
# the living room, and every held connection makes the other lights less stable.
HOLD_SECONDS = 30


class LampError(Exception):
    """The bulb could not be reached or did not confirm a command."""


class Lamp:
    """Connects when there is something to send, and lets go when idle."""

    def __init__(self, hass: HomeAssistant, address: str, name: str) -> None:
        """Initialize the lamp."""
        self._hass = hass
        self.address = address
        self.name = name
        self.state = protocol.State()
        self.on_change: Callable[[], None] | None = None
        self._client: BleakClientWithServiceCache | None = None
        self._lock = asyncio.Lock()
        self._answers: dict[bytes, asyncio.Future[None]] = {}
        self._holder: asyncio.Task[None] | None = None
        self._last_command = 0.0

    async def async_send(self, messages: Iterable[bytes]) -> None:
        """Send messages in order, each confirmed by the bulb. Retries once."""
        messages = list(messages)
        async with self._lock:
            try:
                try:
                    await self._async_exchange_all(messages)
                except (BleakError, TimeoutError) as err:
                    _LOGGER.debug("%s: %r, trying once more", self.name, err)
                    await self._async_disconnect()
                    await self._async_exchange_all(messages)
            except (BleakError, TimeoutError) as err:
                await self._async_disconnect()
                raise LampError(str(err) or "it did not answer") from err
            self._last_command = self._hass.loop.time()
            if self._holder is None or self._holder.done():
                self._holder = self._hass.async_create_background_task(
                    self._async_hold(), f"govee_h6001 hold {self.address}"
                )

    async def async_stop(self) -> None:
        """Hang up for good."""
        if self._holder is not None:
            self._holder.cancel()
            with suppress(asyncio.CancelledError):
                await self._holder
        async with self._lock:
            await self._async_disconnect()

    async def _async_hold(self) -> None:
        """Keep the connection alive until the lamp has been idle for a while."""
        while True:
            await asyncio.sleep(NUDGE_SECONDS)
            async with self._lock:
                idle = self._hass.loop.time() - self._last_command
                if not self._connected or idle >= HOLD_SECONDS:
                    await self._async_disconnect()
                    return
                try:
                    await self._async_exchange_all(protocol.STATUS_REQUESTS[:1])
                except (BleakError, TimeoutError) as err:
                    _LOGGER.debug("%s: lost while idle: %r", self.name, err)
                    await self._async_disconnect()
                    return

    @property
    def _connected(self) -> bool:
        return self._client is not None and self._client.is_connected

    async def _async_exchange_all(self, messages: Iterable[bytes]) -> None:
        client = await self._async_connect()
        for message in messages:
            await self._async_exchange(client, message)

    async def _async_exchange(
        self, client: BleakClientWithServiceCache, message: bytes
    ) -> None:
        """Send one message and wait for its answer, which starts the same way."""
        key = message[:2]
        answer = self._answers[key] = self._hass.loop.create_future()
        try:
            async with asyncio.timeout(ANSWER_TIMEOUT):
                await client.write_gatt_char(WRITE_CHAR, message, response=False)
                await answer
        finally:
            self._answers.pop(key, None)

    def _ble_device(self):
        return bluetooth.async_ble_device_from_address(
            self._hass, self.address, connectable=True
        )

    async def _async_connect(self) -> BleakClientWithServiceCache:
        if self._connected:
            return self._client
        if (device := self._ble_device()) is None:
            raise BleakError("no Bluetooth signal, is its switch on?")
        client = await establish_connection(
            BleakClientWithServiceCache,
            device,
            self.name,
            ble_device_callback=lambda: self._ble_device() or device,
        )
        self._client = client
        await client.start_notify(NOTIFY_CHAR, self._on_notification)
        return client

    async def _async_disconnect(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            with suppress(BleakError, TimeoutError):
                await client.disconnect()

    @callback
    def _on_notification(self, _char, data: bytearray) -> None:
        message = bytes(data)
        if not protocol.is_valid(message):
            return
        state = protocol.apply_status(self.state, message)
        if state != self.state:
            self.state = state
            if self.on_change is not None:
                self.on_change()
        answer = self._answers.get(message[:2])
        if answer is not None and not answer.done():
            answer.set_result(None)
