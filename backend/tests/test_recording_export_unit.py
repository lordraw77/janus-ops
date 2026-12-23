"""Recordings as plain text and JSON (terminal/export.py)."""

import json
from pathlib import Path

from janus_ops.terminal import export


def cast(tmp_path: Path, *chunks: str) -> Path:
    path = tmp_path / "s.cast"
    header = {"version": 2, "width": 80, "height": 24, "timestamp": 1_700_000_000}
    events = [[float(i), "o", data] for i, data in enumerate(chunks, 1)]
    path.write_text("".join(json.dumps(row) + "\n" for row in [header, *events]))
    return path


def text_of(path: Path) -> list[str]:
    return [line for _, line in export.lines(path)]


def test_colours_titles_and_editing_are_applied(tmp_path: Path) -> None:
    path = cast(
        tmp_path,
        "\x1b]0;root@web\x07\x1b[01;32mroot@web\x1b[00m:~# lx\b \bs\r\n",
        "10%\r55%\r100%\x1b[K\r\n",
        "abc\x1b[2Dx\r\n\r\nend",
    )
    assert text_of(path) == ["root@web:~# ls", "100%", "axc", "", "end"]


def test_sequence_split_between_chunks(tmp_path: Path) -> None:
    assert text_of(cast(tmp_path, "a\x1b[3", "1mred\x1b]0;ti", "tle\x07!\r\n")) == ["ared!"]


def test_full_screen_programs_are_summarised(tmp_path: Path) -> None:
    path = cast(tmp_path, "$ vim x\r\n\x1b[?1049h\x1b[Hsecret draft\r\n", "\x1b[?1049l$ \r\n")
    assert text_of(path) == ["$ vim x", export.FULL_SCREEN, "$"]


def test_json_is_valid_and_timed(tmp_path: Path) -> None:
    path = cast(tmp_path, "one\r\n", "two\r\n")
    data = json.loads("".join(export.as_json(path, {"node": "web"})))
    assert data["session"] == {"node": "web", "cols": 80, "rows": 24}
    assert [(ln["t"], ln["text"]) for ln in data["lines"]] == [(1.0, "one"), (2.0, "two")]
    assert data["lines"][0]["time"] == "2023-11-14T22:13:21.000+00:00"
    assert json.loads("".join(export.as_json(cast(tmp_path), {})))["lines"] == []
