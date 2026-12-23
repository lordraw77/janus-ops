"""The syslog receiver's parsing, framing and limits (monitoring/syslog.py)."""

import pytest

from janus_ops.monitoring import syslog
from janus_ops.monitoring.syslog import Message, parse


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (b"<34>Oct 11 22:14:15 web su: failed for root", Message(4, 2, "su", "failed for root")),
        (b"<13>Dec  3 10:00:00 web app[12]: hi", Message(1, 5, "app", "hi")),
        (
            b'<165>1 2026-12-23T10:00:00Z web nginx 7 ID1 [a@1 k="x]y"] \xef\xbb\xbfdown',
            Message(20, 5, "nginx", "down"),
        ),
        (b"<14>1 - - - - - - plain", Message(1, 6, None, "plain")),
        (b"<166>2026-12-23T10:00:00.1Z esx Hostd: ready\n", Message(20, 6, "Hostd", "ready")),
        (b"no header at all\x00", Message(1, 5, None, "no header at all")),
        (b"<999>odd", Message(1, 5, None, "<999>odd")),
    ],
)
def test_parse(raw: bytes, expected: Message) -> None:
    assert parse(raw) == expected


def test_parse_empty_and_long() -> None:
    assert parse(b"\n") is None
    long = parse(b"x" * 100_000)
    assert long is not None and len(long.message) == syslog.MAX_MESSAGE


def test_both_tcp_framings_and_partial_data() -> None:
    buffer = bytearray(b"<13>one\n7 <13>two<13>thr")
    assert syslog.split_frames(buffer) == [b"<13>one", b"<13>two"]
    buffer.extend(b"ee\n12 <13>")
    assert syslog.split_frames(buffer) == [b"<13>three"]
    assert bytes(buffer) == b"12 <13>"


@pytest.mark.parametrize("data", [b"999999 <13>x", b"x" * 20_000])
def test_oversized_frames_are_refused(data: bytes) -> None:
    with pytest.raises(ValueError):
        syslog.split_frames(bytearray(data))


def test_addresses_and_rate_limit() -> None:
    assert syslog.normalise("::ffff:10.0.0.1") == "10.0.0.1"
    assert syslog.normalise("web01") is None
    limit = syslog.RateLimit(2)
    assert [limit.allow("a", 1), limit.allow("a", 2), limit.allow("a", 3)] == [True, True, False]
    assert limit.allow("b", 3) and limit.allow("a", 61)
