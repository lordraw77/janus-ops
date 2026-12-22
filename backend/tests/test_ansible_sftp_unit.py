"""SFTP and SCP sources (F6): URL parsing and the canonical form kept in the source config."""

from pathlib import Path

import pytest

from janus_ops.ansible.catalog import MAX_FILE_BYTES, MAX_TREE_FILES, CatalogError
from janus_ops.ansible.sftp_source import _read_local, canonical_url, parse_url


def test_url_with_user_port_and_directory() -> None:
    parsed = parse_url("sftp://deploy@files.example.lan:2222/srv/ansible/")
    assert parsed == {
        "host": "files.example.lan",
        "port": 2222,
        "username": "deploy",
        "path": "/srv/ansible",
    }
    assert canonical_url(parsed) == "sftp://deploy@files.example.lan:2222/srv/ansible"


def test_url_without_user_uses_default_port() -> None:
    parsed = parse_url("sftp://10.0.0.8/opt/playbooks")
    assert parsed["port"] == 22
    assert parsed["username"] is None
    assert canonical_url({**parsed, "username": "ops"}) == "sftp://ops@10.0.0.8/opt/playbooks"


def test_ipv6_host_is_bracketed_in_the_canonical_url() -> None:
    parsed = parse_url("sftp://[2001:db8::5]:2200/x")
    assert parsed["host"] == "2001:db8::5"
    assert canonical_url({**parsed, "username": "u"}) == "sftp://u@[2001:db8::5]:2200/x"


@pytest.mark.parametrize(
    "url",
    [
        "sftp://host/../etc",
        "sftp://host/a/../../b",
        "sftp://host:70000/x",
        "sftp://host",
        "https://host/x",
        "sftp://us er@host/x",
    ],
)
def test_bad_urls_are_refused(url: str) -> None:
    with pytest.raises(CatalogError) as exc:
        parse_url(url)
    assert exc.value.code == "invalid_sftp_url"


def test_scp_url_has_its_own_scheme_and_canonical_form() -> None:
    parsed = parse_url("scp://ops@router.lan:2200/etc/config/", "scp")
    assert parsed["path"] == "/etc/config"
    assert canonical_url(parsed, "scp") == "scp://ops@router.lan:2200/etc/config"


@pytest.mark.parametrize(
    ("url", "scheme", "code"),
    [
        ("sftp://h/x", "scp", "invalid_scp_url"),
        ("scp://h/x", "sftp", "invalid_sftp_url"),
        ("scp://h/a/../b", "scp", "invalid_scp_url"),
        ("scp://h", "scp", "invalid_scp_url"),
    ],
)
def test_scheme_must_match_the_source_kind(url: str, scheme: str, code: str) -> None:
    with pytest.raises(CatalogError) as exc:
        parse_url(url, scheme)
    assert exc.value.code == code


def test_local_tree_skips_links_big_files_and_skipped_dirs(tmp_path: Path) -> None:
    (tmp_path / "site.yml").write_text("- hosts: all\n")
    (tmp_path / "roles").mkdir()
    (tmp_path / "roles" / "t.yml").write_text("x")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HEAD").write_text("ref")
    (tmp_path / "big.bin").write_bytes(b"0" * (MAX_FILE_BYTES + 1))
    (tmp_path / "link").symlink_to("/etc/passwd")
    assert sorted(_read_local(tmp_path)) == ["roles/t.yml", "site.yml"]


def test_local_tree_refuses_too_many_files(tmp_path: Path) -> None:
    for i in range(MAX_TREE_FILES + 1):
        (tmp_path / f"f{i}").write_text("x")
    with pytest.raises(CatalogError) as exc:
        _read_local(tmp_path)
    assert exc.value.code == "too_many_files"
