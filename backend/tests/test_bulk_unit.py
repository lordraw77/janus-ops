"""Bulk load of nodes from CSV: parsing and ordering (no database)."""

import pytest

from janus_ops.inventory import bulk


def test_comma_file() -> None:
    rows, delim = bulk.parse("name,address,tags\nweb01,10.0.0.1,a|b\nweb02,10.0.0.2,\n")
    assert delim == ","
    assert [r.cells["name"] for r in rows] == ["web01", "web02"]
    assert rows[0].line == 2
    assert bulk._split(rows[0].cells["tags"], delim) == ["a", "b"]


def test_excel_semicolon_file_with_bom_and_aliases() -> None:
    rows, delim = bulk.parse("﻿Name;Host;Env;Tags\nweb01;10.0.0.1;Prod;a,b\n")
    assert delim == ";"
    assert rows[0].cells == {
        "name": "web01",
        "address": "10.0.0.1",
        "environment": "Prod",
        "tags": "a,b",
    }
    # the comma is free to separate values when the delimiter is a semicolon
    assert bulk._split("a,b|c", ";") == ["a", "b", "c"]


def test_split_keeps_the_delimiter_out() -> None:
    assert bulk._split("a;b|c", ",") == ["a", "b", "c"]
    assert bulk._split("a,b|c", ";") == ["a", "b", "c"]


@pytest.mark.parametrize(
    ("content", "code"),
    [
        ("", "empty_file"),
        ("\n\n", "empty_file"),
        ("name,address\n", "no_rows"),
        ("name,color\nweb01,red\n", "unknown_column:color"),
        ("name,name,address\na,b,c\n", "duplicate_column"),
        ("name,tags\nweb01,a\n", "missing_column:address"),
    ],
)
def test_unusable_files(content: str, code: str) -> None:
    with pytest.raises(bulk.BulkError, match=code):
        bulk.parse(content)


def test_too_many_rows() -> None:
    body = "name,address\n" + "".join(f"n{i},10.0.0.1\n" for i in range(bulk.MAX_ROWS + 1))
    with pytest.raises(bulk.BulkError, match="too_many_rows"):
        bulk.parse(body)


def test_short_rows_are_padded() -> None:
    rows, _ = bulk.parse("name,address,description\nweb01,10.0.0.1\n")
    assert rows[0].cells["description"] == ""


def test_parents_go_first_and_loops_are_found() -> None:
    rows, _ = bulk.parse(
        "name,address,parent\n"
        "child,10.0.0.2,router\n"
        "router,10.0.0.1,\n"
        "a,10.0.0.3,b\n"
        "b,10.0.0.4,a\n"
        "orphan,10.0.0.5,not-in-file\n"
    )
    ordered, looped = bulk._order(rows)
    names = [r.cells["name"] for r in ordered]
    assert names.index("router") < names.index("child")
    assert "orphan" in names  # a parent outside the file is looked up in the inventory
    assert sorted(r.cells["name"] for r in looped) == ["a", "b"]
