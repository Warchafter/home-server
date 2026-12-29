"""Messages of the Govee H6001 bulb (hardware 3.01.01, firmware 3.00.09).

Every message is 20 bytes: type, command, payload, zeros, XOR of the rest.
Type 0x33 changes something and is answered by 33 <command> 00. Type 0xaa asks
for a status and is answered by aa <command> <values>.

Checked on the real bulb on 2026-12-28. Older H6001s take brightness as 0-255
and colour mode 0x02 instead (github.com/chvolkmann/govee_btled).
"""

from __future__ import annotations

from dataclasses import dataclass, replace

SET = 0x33
GET = 0xAA

POWER = 0x01
BRIGHTNESS = 0x04
COLOR = 0x05
MODE_STATIC = 0x0D

MIN_KELVIN = 2700
MAX_KELVIN = 6500


def build(kind: int, command: int, *payload: int) -> bytes:
    """Build a complete message."""
    body = bytes((kind, command, *payload)).ljust(19, b"\0")
    return body + bytes((_xor(body),))


def _xor(data: bytes) -> int:
    result = 0
    for byte in data:
        result ^= byte
    return result


def power(on: bool) -> bytes:
    """Switch the bulb on or off."""
    return build(SET, POWER, int(on))


def brightness(percent: int) -> bytes:
    """Set the brightness, 1-100."""
    return build(SET, BRIGHTNESS, min(100, max(1, percent)))


def color(red: int, green: int, blue: int) -> bytes:
    """Show a colour."""
    return build(SET, COLOR, MODE_STATIC, red, green, blue)


def white(kelvin: int, rgb: tuple[int, int, int]) -> bytes:
    """Show white. The app sends the matching RGB along, so this does too."""
    kelvin = min(MAX_KELVIN, max(MIN_KELVIN, kelvin))
    return build(
        SET, COLOR, MODE_STATIC, 255, 255, 255, kelvin >> 8, kelvin & 0xFF, *rgb
    )


STATUS_REQUESTS = tuple(build(GET, item) for item in (POWER, BRIGHTNESS, COLOR))


@dataclass(frozen=True)
class State:
    """What is known about the bulb. kelvin is set only while it shows white."""

    on: bool | None = None
    percent: int | None = None
    rgb: tuple[int, int, int] | None = None
    kelvin: int | None = None


def is_valid(message: bytes) -> bool:
    """Return whether a message arrived whole."""
    return len(message) == 20 and _xor(message) == 0


def apply_status(state: State, message: bytes) -> State:
    """Return the state updated with a status answer."""
    if message[0] != GET:
        return state
    if message[1] == POWER:
        return replace(state, on=message[2] != 0)
    if message[1] == BRIGHTNESS:
        return replace(state, percent=min(100, message[2]))
    if message[1] == COLOR and message[2] == MODE_STATIC:
        # In white mode the RGB bytes still hold the colour shown before.
        kelvin = int.from_bytes(message[6:8])
        if kelvin:
            return replace(state, kelvin=kelvin)
        return replace(state, rgb=tuple(message[3:6]), kelvin=None)
    return state
