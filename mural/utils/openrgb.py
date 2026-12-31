# mural/utils/openrgb.py
#
# Mural — Animated Wallpaper Platform for Linux
# GPL v3 — see LICENSE

"""The lights in the PC, through OpenRGB's SDK server.

Written from OpenRGB's public documentation, Documentation/OpenRGBSDK.md.
"""

from __future__ import annotations

import socket
import struct

from mural.utils.tools import ToolError

OPENRGB_HOST = "127.0.0.1"
OPENRGB_PORT = 6742

_MAGIC = b"ORGB"
_COUNT = 0
_DEVICE = 1
_VERSION = 40
_CLIENT_NAME = 50
_UPDATE_LEDS = 1050
_CUSTOM_MODE = 1100

# The newest version of the protocol that _Reader understands
_NEWEST = 3


class _Connection:
    def __init__(self) -> None:
        try:
            self._sock = socket.create_connection((OPENRGB_HOST, OPENRGB_PORT), timeout=3.0)
        except OSError:
            raise ToolError("OpenRGB isn't running, or its SDK server is off.") from None

    def __enter__(self) -> _Connection:
        return self

    def __exit__(self, *_exc: object) -> None:
        self._sock.close()

    def send(self, device: int, packet: int, data: bytes = b"") -> None:
        self._sock.sendall(_MAGIC + struct.pack("<III", device, packet, len(data)) + data)

    def ask(self, device: int, packet: int, data: bytes = b"") -> bytes:
        self.send(device, packet, data)
        while True:
            magic, _device, answer, size = struct.unpack("<4sIII", self._read(16))
            if magic != _MAGIC:
                raise ToolError("OpenRGB sent something unexpected.")
            content = self._read(size)
            if answer == packet:  # and not a message that the list of devices has changed
                return content

    def _read(self, size: int) -> bytes:
        data = b""
        while len(data) < size:
            chunk = self._sock.recv(size - len(data))
            if not chunk:
                raise ToolError("OpenRGB closed the connection.")
            data += chunk
        return data


class _Reader:
    """Reads a device's description from left to right."""

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._at = 0

    def number(self, kind: str) -> int:
        value = struct.unpack_from("<" + kind, self._data, self._at)[0]
        self._at += struct.calcsize("<" + kind)
        return value

    def skip(self, size: int) -> None:
        self._at += size

    def text(self) -> str:
        size = self.number("H")
        value = self._data[self._at:self._at + size]
        self._at += size
        return value.rstrip(b"\0").decode("utf-8", errors="replace")


def _lights_of(data: bytes, version: int) -> int:
    """How many lights a device has."""
    reader = _Reader(data)
    reader.skip(4 + 4)  # size, type
    for _ in range(6 if version >= 1 else 5):  # name, vendor since version 1, description, version, serial, location
        reader.text()
    modes = reader.number("H")
    reader.skip(4)  # active mode
    for _ in range(modes):
        reader.text()
        reader.skip(4 * (12 if version >= 3 else 9))  # brightness since version 3
        reader.skip(4 * reader.number("H"))  # colours
    for _ in range(reader.number("H")):  # zones
        reader.text()
        reader.skip(4 * 4)  # type, fewest, most and number of lights
        reader.skip(reader.number("H"))  # matrix
    return reader.number("H")


def is_available() -> bool:
    """Whether OpenRGB's SDK server is there."""
    try:
        with _Connection():
            return True
    except ToolError:
        return False


def set_all_devices_color(r: int, g: int, b: int) -> int:
    """Give every light this colour. Returns how many devices have changed."""
    changed = 0
    try:
        with _Connection() as rgb:
            rgb.send(0, _CLIENT_NAME, b"Mural\0")
            version = min(_NEWEST, struct.unpack("<I", rgb.ask(0, _VERSION, struct.pack("<I", _NEWEST)))[0])
            count = struct.unpack_from("<I", rgb.ask(0, _COUNT))[0]
            for device in range(count):
                request = struct.pack("<I", version) if version else b""
                lights = _lights_of(rgb.ask(device, _DEVICE, request), version)
                if not lights:
                    continue
                # Otherwise an effect that is running would go on.
                rgb.send(device, _CUSTOM_MODE)
                colours = struct.pack("<H", lights) + bytes([r, g, b, 0]) * lights
                rgb.send(device, _UPDATE_LEDS, struct.pack("<I", 4 + len(colours)) + colours)
                changed += 1
    except (OSError, struct.error) as exc:
        raise ToolError(f"OpenRGB doesn't answer as expected: {exc}") from exc
    if not changed:
        raise ToolError("OpenRGB is running, but it found no lights.")
    return changed


def set_color_from_hex(colour: str) -> int:
    """Give every light a colour like ``"#ff8800"``. Returns how many devices have changed."""
    return set_all_devices_color(*bytes.fromhex(colour.lstrip("#")))
