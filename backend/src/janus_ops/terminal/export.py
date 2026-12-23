"""A recording (asciicast v2) as readable lines: for the text and JSON downloads.

This is not a terminal emulator. It applies what a shell does inside one line (backspace,
carriage return, cursor left/right, erase) and drops colours and titles. What full-screen
programs (vim, top, less) draw on the alternate screen is replaced by one marker line. The
.cast file stays the exact record.
"""

import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

MAX_COLUMNS = 4096
FULL_SCREEN = "[full-screen application]"

_TOKEN = re.compile(
    r"\x1b\[(?P<params>[0-?]*)[ -/]*(?P<final>[@-~])"  # CSI
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC (window title, ...)
    r"|\x1b[P^_][^\x1b]*\x1b\\"  # DCS, PM, APC
    r"|\x1b[ -/]*[0-~]"  # other escape sequences
    r"|(?P<text>[^\x00-\x1f\x7f-\x9f]+)"
    r"|(?P<ctl>[\x00-\x1a\x1c-\x1f\x7f-\x9f])"
)
# an escape sequence cut by the end of a chunk: kept for the next one
_PARTIAL = re.compile(r"\x1b(?:\[[0-?]*[ -/]*|\][^\x07\x1b]*\x1b?|[P^_][^\x1b]*\x1b?|[ -/]*)$")


class _Lines:
    def __init__(self) -> None:
        self.chars: list[str] = []
        self.col = 0
        self.at: float | None = None  # when the first character of the line was shown
        self.alternate = False
        self.done: list[tuple[float, str]] = []

    def end(self, now: float) -> None:
        line = "".join(self.chars).rstrip()
        self.done.append((now if self.at is None else self.at, line))
        self.chars, self.col, self.at = [], 0, None

    def put(self, text: str, now: float) -> None:
        for ch in text:
            if self.col >= MAX_COLUMNS:
                self.end(now)
            if self.at is None:
                self.at = now
            if self.col >= len(self.chars):
                self.chars.extend(" " * (self.col - len(self.chars)))
                self.chars.append(ch)
            else:
                self.chars[self.col] = ch
            self.col += 1

    def csi(self, params: str, final: str, now: float) -> None:
        if params.startswith("?"):
            modes = set(params[1:].split(";"))
            if final in "hl" and modes & {"47", "1047", "1049"}:
                if final == "h" and not self.alternate:
                    if self.chars:
                        self.end(now)
                    self.put(FULL_SCREEN, now)
                    self.end(now)
                self.alternate = final == "h"
            return
        if self.alternate:
            return
        first = params.split(";")[0]
        n = min(int(first), MAX_COLUMNS) if first.isdigit() else 0
        if final == "C":
            self.col = min(self.col + max(n, 1), MAX_COLUMNS)
        elif final == "D":
            self.col = max(self.col - max(n, 1), 0)
        elif final == "G":
            self.col = max(n, 1) - 1
        elif final == "K":
            if n == 0:
                del self.chars[self.col :]
            elif n == 1:
                self.chars[: self.col + 1] = " " * len(self.chars[: self.col + 1])
            else:
                self.chars = []
        elif final == "P":
            del self.chars[self.col : self.col + max(n, 1)]
        elif final == "@":
            self.chars[self.col : self.col] = " " * max(n, 1)
        elif final in "HJ" and self.chars:  # the screen is cleared or redrawn
            self.end(now)

    def feed(self, data: str, now: float) -> str:
        """Returns what is left of `data`: the start of a sequence not complete yet."""
        partial = _PARTIAL.search(data)
        rest = ""
        if partial and len(partial.group()) < 1024:
            data, rest = data[: partial.start()], partial.group()
        for m in _TOKEN.finditer(data):
            if m["final"]:
                self.csi(m["params"], m["final"], now)
            elif self.alternate:
                continue
            elif m["text"]:
                self.put(m["text"], now)
            elif m["ctl"] == "\n":
                self.end(now)
            elif m["ctl"] == "\r":
                self.col = 0
            elif m["ctl"] == "\b":
                self.col = max(self.col - 1, 0)
            elif m["ctl"] == "\t":
                self.col = min((self.col // 8 + 1) * 8, MAX_COLUMNS)
        return rest


def header(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as f:
        data: dict[str, Any] = json.loads(f.readline() or "{}")
    return data


def lines(path: Path) -> Iterator[tuple[float, str]]:
    """(seconds from the start, text) of every line shown in the session."""
    screen = _Lines()
    rest = ""
    now = 0.0
    with path.open(encoding="utf-8") as f:
        f.readline()  # header
        for raw in f:
            try:
                now, kind, data = json.loads(raw)
            except ValueError:  # the last line of a session still being written
                break
            if kind != "o":
                continue
            rest = screen.feed(rest + data, now)
            yield from screen.done
            screen.done.clear()
    if screen.chars:
        screen.end(now)
        yield from screen.done


def as_text(path: Path, meta: dict[str, Any]) -> Iterator[str]:
    for key, value in meta.items():
        yield f"# {key}: {'' if value is None else value}\n"
    yield "\n"
    for _, line in lines(path):
        yield line + "\n"


def as_json(path: Path, meta: dict[str, Any]) -> Iterator[str]:
    head = header(path)
    start = datetime.fromtimestamp(head.get("timestamp", 0), UTC)
    session = {**meta, "cols": head.get("width"), "rows": head.get("height")}
    yield '{"session": ' + json.dumps(session) + ', "lines": ['
    separator = "\n"
    for seconds, line in lines(path):
        when = (start + timedelta(seconds=seconds)).isoformat(timespec="milliseconds")
        yield separator + json.dumps({"t": round(seconds, 3), "time": when, "text": line})
        separator = ",\n"
    yield "\n]}\n"
