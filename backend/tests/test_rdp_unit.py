"""The Guacamole protocol and the handshake with guacd, against a scripted fake guacd."""

import asyncio

import pytest

from janus_ops.rdp import guac


def test_encode_counts_characters_not_bytes() -> None:
    assert guac.encode("select", "rdp") == "6.select,3.rdp;"
    assert guac.encode("", "abc") == "0.,3.abc;"
    assert guac.encode("clipboard", "è€") == "9.clipboard,2.è€;"  # lengths are in characters


def test_parse_round_trips_and_refuses_garbage() -> None:
    elements = ["connect", "a,b;c", "", "è"]
    assert guac.parse(guac.encode(*elements)) == elements
    for bad in ("x.abc;", "3.ab;", "3.abcd;", "3.abc"):
        with pytest.raises(guac.GuacError):
            guac.parse(bad)


def _stream(chunks: list[bytes]) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    for c in chunks:
        reader.feed_data(c)
    reader.feed_eof()
    return reader


def test_reader_returns_only_whole_instructions_even_across_chunks() -> None:
    async def go() -> list[str | None]:
        raw = (guac.encode("sync", "1") + guac.encode("size", "0", "10", "20")).encode()
        r = guac.Reader(_stream([raw[:5], raw[5:9], raw[9:]]))
        out = [await r.read(), await r.read()]
        return out

    got = asyncio.run(go())
    assert "".join(g or "" for g in got) == guac.encode("sync", "1") + guac.encode(
        "size", "0", "10", "20"
    )
    assert all(g and g.endswith(";") for g in got[:1])


def test_reader_splits_a_multibyte_character_between_chunks() -> None:
    async def go() -> str | None:
        raw = guac.encode("clipboard", "€uro").encode()
        cut = raw.index("€".encode()) + 1  # in the middle of the euro sign
        return await guac.Reader(_stream([raw[:cut], raw[cut:]])).read()

    assert asyncio.run(go()) == guac.encode("clipboard", "€uro")


def test_handshake_sends_the_connection_parameters_in_guacds_order() -> None:
    sent: list[str] = []

    async def go() -> str:
        async def serve(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            sent.append((await r.readuntil(b";")).decode())  # select
            w.write(
                guac.encode(
                    "args", "VERSION_1_5_0", "hostname", "port", "username", "password", "unknown"
                ).encode()
            )
            await w.drain()
            got = ""
            sr = guac.Reader(r)
            while "7.connect" not in got:
                part = await sr.read()
                assert part is not None
                got += part
            sent.append(got)
            # `sync` arrives glued to `ready`: it must not be lost
            w.write((guac.encode("ready", "conn-1") + guac.encode("sync", "0")).encode())
            await w.drain()
            w.close()  # the server only finishes once every connection is closed

        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server:
            r, w = await asyncio.open_connection("127.0.0.1", port)
            reader = guac.Reader(r)
            try:
                conn = await guac.handshake(
                    reader,
                    w,
                    "rdp",
                    {"hostname": "10.0.0.5", "port": "3389", "username": "jane", "password": "pw"},
                    (1280, 720, 96),
                )
                assert await reader.read() == guac.encode("sync", "0")
                return conn
            finally:
                w.close()

    assert asyncio.run(go()) == "conn-1"
    assert sent[0] == "6.select,3.rdp;"
    connect = sent[1]
    assert guac.encode("size", "1280", "720", "96") in connect
    assert guac.encode("connect", "VERSION_1_5_0", "10.0.0.5", "3389", "jane", "pw", "") in connect


def test_handshake_reports_a_refusal_from_guacd() -> None:
    async def go() -> None:
        async def serve(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            await r.readuntil(b";")
            w.write(guac.encode("error", "Upstream error", "519").encode())
            await w.drain()
            w.close()

        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server:
            r, w = await asyncio.open_connection("127.0.0.1", port)
            try:
                await guac.handshake(guac.Reader(r), w, "rdp", {}, (800, 600, 96))
            finally:
                w.close()

    with pytest.raises(guac.GuacError) as exc:
        asyncio.run(go())
    assert exc.value.code == "guacd_error" and exc.value.detail == "Upstream error"
