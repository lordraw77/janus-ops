"""The Guacamole protocol: instructions `LEN.VALUE,LEN.VALUE;`, lengths in characters.

Only what the gateway needs: encode an instruction, read complete instructions from a byte stream,
and the handshake with guacd (select, args, size/audio/video/image, connect, ready).
"""

import asyncio
import codecs
from collections.abc import Mapping

MAX_INSTRUCTION = 1 << 20  # a protocol line longer than this is not a Guacamole peer
HANDSHAKE_TIMEOUT_S = 15


class GuacError(Exception):
    """The peer broke the protocol or refused the connection; `code` is shown to the user."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


def encode(*elements: str) -> str:
    return ",".join(f"{len(e)}.{e}" for e in elements) + ";"


def parse(instruction: str) -> list[str]:
    """The elements of one complete instruction (ending in ';')."""
    out: list[str] = []
    i = 0
    n = len(instruction)
    while i < n:
        dot = instruction.find(".", i)
        if dot < 0:
            raise GuacError("bad_instruction")
        try:
            length = int(instruction[i:dot])
        except ValueError:
            raise GuacError("bad_instruction") from None
        start = dot + 1
        end = start + length
        if length < 0 or end >= n + 1 or instruction[end : end + 1] not in (",", ";"):
            raise GuacError("bad_instruction")
        out.append(instruction[start:end])
        if instruction[end] == ";":
            return out
        i = end + 1
    raise GuacError("bad_instruction")


class Reader:
    """Complete instructions from a byte stream, as text; a partial one waits for the rest."""

    def __init__(self, stream: asyncio.StreamReader) -> None:
        self._stream = stream
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._buffer = ""

    async def read(self, first_only: bool = False) -> str | None:
        """One or more complete instructions (just the first with `first_only`), or None at the
        end of the stream."""
        while True:
            cut = self._complete_prefix(first_only)
            if cut:
                out, self._buffer = self._buffer[:cut], self._buffer[cut:]
                return out
            chunk = await self._stream.read(65536)
            if not chunk:
                return None
            self._buffer += self._decoder.decode(chunk)
            if len(self._buffer) > MAX_INSTRUCTION:
                raise GuacError("instruction_too_long")

    def _complete_prefix(self, first_only: bool) -> int:
        """The length of the longest prefix of the buffer made of whole instructions (of the first
        one only, with `first_only`)."""
        buf = self._buffer
        i = 0
        last = 0
        n = len(buf)
        while i < n:
            dot = buf.find(".", i)
            if dot < 0:
                break
            try:
                length = int(buf[i:dot])
            except ValueError:
                raise GuacError("bad_instruction") from None
            end = dot + 1 + length
            if end >= n:
                break
            sep = buf[end]
            if sep == ";":
                last = end + 1
                if first_only:
                    return last
                i = last
            elif sep == ",":
                i = end + 1
            else:
                raise GuacError("bad_instruction")
        return last


async def handshake(
    reader: Reader,
    writer: asyncio.StreamWriter,
    protocol: str,
    params: Mapping[str, str],
    size: tuple[int, int, int],
) -> str:
    """select → args → size, audio, video, image, connect → ready. Returns guacd's connection id.
    `params` are the values for the arguments guacd lists; the ones it lists that we do not set go
    empty, and `VERSION_x_y_z` is echoed back as the protocol requires."""
    writer.write(encode("select", protocol).encode())
    await writer.drain()
    args = await _expect(reader, "args")
    width, height, dpi = size
    writer.write(
        (
            encode("size", str(width), str(height), str(dpi))
            + encode("audio")
            + encode("video")
            + encode("image", "image/png", "image/jpeg", "image/webp")
            + encode("timezone", params.get("timezone", "UTC"))
            + encode(
                "connect",
                *(a if a.startswith("VERSION_") else params.get(a, "") for a in args[1:]),
            )
        ).encode()
    )
    await writer.drain()
    ready = await _expect(reader, "ready")
    return ready[1] if len(ready) > 1 else ""


async def _expect(reader: Reader, opcode: str) -> list[str]:
    data = await asyncio.wait_for(reader.read(first_only=True), HANDSHAKE_TIMEOUT_S)
    if data is None:
        raise GuacError("guacd_closed")
    elements = parse(data)
    if elements[0] == "error":
        raise GuacError("guacd_error", elements[1] if len(elements) > 1 else "")
    if elements[0] != opcode:
        raise GuacError("unexpected_instruction", elements[0])
    return elements
