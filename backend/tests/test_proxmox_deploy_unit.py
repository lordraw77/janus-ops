"""Cloud-init VM deploy on Proxmox: sizes, cloud-init lines, images and storages."""

import pytest

from janus_ops.proxmox import deploy
from janus_ops.proxmox.deploy import DeployError


@pytest.mark.parametrize(
    ("text", "mib"),
    [("1gb", 1024), ("16 GB", 16384), ("512mb", 512), ("1.5g", 1536), ("2", 2048), ("1T", 1048576)],
)
def test_ram_is_converted_to_mib(text: str, mib: int) -> None:
    assert deploy.ram_mb(text) == mib


@pytest.mark.parametrize("text", ["", "abc", "16 parsec", "64mb", "99999999g", "-1"])
def test_bad_ram_is_refused(text: str) -> None:
    with pytest.raises(DeployError) as exc:
        deploy.ram_mb(text)
    assert exc.value.code == "invalid_ram"


def test_disk_is_whole_gib_rounded_up() -> None:
    assert deploy.disk_gb("32") == 32
    assert deploy.disk_gb("32G") == 32
    assert deploy.disk_gb("1500mb") == 2
    assert deploy.disk_gb("1t") == 1024
    with pytest.raises(DeployError):
        deploy.disk_gb("0")


def test_disk_size_from_a_config_line() -> None:
    assert deploy.config_size_mib("ceph:vm-100-disk-0,discard=on,size=3584M") == 3584
    assert deploy.config_size_mib("local:100/x,size=10G") == 10240
    assert deploy.config_size_mib("local:100/x") is None


def test_ipconfig() -> None:
    assert deploy.ipconfig("dhcp", None) == "ip=dhcp"
    assert deploy.ipconfig("", "10.0.0.1") == "ip=dhcp"
    assert deploy.ipconfig("10.0.0.5/24", "10.0.0.1") == "ip=10.0.0.5/24,gw=10.0.0.1"
    assert deploy.ipconfig("10.0.0.5", None) == "ip=10.0.0.5/24"
    for ip, gw, code in [
        ("10.0.0.5/24", "10.9.0.1", "invalid_gateway"),
        ("10.0.0.5/24", "10.0.0.5", "invalid_gateway"),
        ("10.0.0.5/24", "nope", "invalid_gateway"),
        ("10.0.0.0/24", None, "invalid_ip"),
        ("fe80::1/64", None, "invalid_ip"),
        ("300.1.1.1", None, "invalid_ip"),
        ("ip=dhcp,gw=1.1.1.1", None, "invalid_ip"),
    ]:
        with pytest.raises(DeployError) as exc:
            deploy.ipconfig(ip, gw)
        assert exc.value.code == code


def test_cloudinit_fields() -> None:
    out = deploy.cloudinit("ops", "pw", "ssh-ed25519 AAAA me@x\n", "dhcp", None, "1.1.1.1, 9.9.9.9")
    assert out == {
        "ipconfig0": "ip=dhcp",
        "ciuser": "ops",
        "cipassword": "pw",
        "sshkeys": "ssh-ed25519%20AAAA%20me%40x",
        "nameserver": "1.1.1.1 9.9.9.9",
    }
    assert deploy.cloudinit(None, None, None, "dhcp", None, None) == {"ipconfig0": "ip=dhcp"}
    with pytest.raises(DeployError):
        deploy.cloudinit(None, None, "not a key", "dhcp", None, None)
    with pytest.raises(DeployError):
        deploy.cloudinit(None, None, None, "dhcp", None, "dns.example")


RESOURCES = [
    {"type": "storage", "node": "pve1", "storage": "ceph", "plugintype": "rbd", "shared": 1,
     "content": "images,rootdir", "status": "available", "maxdisk": 100, "disk": 40},
    {"type": "storage", "node": "pve1", "storage": "local-lvm", "plugintype": "lvmthin",
     "content": "images,rootdir", "status": "available", "maxdisk": 500, "disk": 100},
    {"type": "storage", "node": "pve1", "storage": "cephfs", "plugintype": "cephfs", "shared": 1,
     "content": "iso,import", "status": "available"},
    {"type": "storage", "node": "pve1", "storage": "local", "plugintype": "dir",
     "content": "iso,vztmpl", "status": "available"},
    {"type": "storage", "node": "pve1", "storage": "down", "plugintype": "dir",
     "content": "images", "status": "unknown"},
    {"type": "storage", "node": "pve2", "storage": "other", "plugintype": "dir",
     "content": "images", "status": "available", "maxdisk": 10, "disk": 0},
]  # fmt: skip
CONFIGS = {"cephfs": {"path": "/mnt/pve/cephfs"}, "local": {"path": "/var/lib/vz"}}


def test_disk_storages_put_ceph_first_and_skip_what_cannot_hold_disks() -> None:
    got = deploy.disk_storages(RESOURCES, "pve1")
    assert [s["storage"] for s in got] == ["ceph", "local-lvm"]
    assert got[0]["ceph"] and got[0]["kind"] == "ceph" and got[0]["avail"] == 60
    assert not got[1]["ceph"]


def test_image_storages_and_the_configured_path() -> None:
    stores = deploy.image_storages(RESOURCES, CONFIGS, "pve1")
    assert [(s["storage"], s["content"], s["dir"]) for s in stores] == [
        ("cephfs", "import", "/mnt/pve/cephfs/import"),
        ("cephfs", "iso", "/mnt/pve/cephfs/template/iso"),
        ("local", "iso", "/var/lib/vz/template/iso"),
    ]
    allowed = lambda p: [(s["storage"], s["content"]) for s in stores if deploy.path_allows(p, s)]  # noqa: E731
    assert len(allowed(None)) == 3
    assert allowed("/mnt/pve/cephfs") == [("cephfs", "import"), ("cephfs", "iso")]
    assert allowed("/var/lib/vz/template/iso/") == [("local", "iso")]
    assert allowed("/srv/nowhere") == []


def test_network_file_systems_are_mounted_under_mnt_pve_without_a_path_in_the_config() -> None:
    nas = {"type": "storage", "node": "pve", "storage": "bcknas", "plugintype": "cifs",
           "content": "backup,import,iso,images", "status": "available"}  # fmt: skip
    got = deploy.image_storages([nas], {"bcknas": {"server": "10.0.0.9", "share": "bck"}}, "pve")
    assert [(s["content"], s["dir"]) for s in got] == [
        ("import", "/mnt/pve/bcknas/import"),
        ("iso", "/mnt/pve/bcknas/template/iso"),
    ]
    assert deploy.path_allows("/mnt/pve/bcknas", got[1])


def test_image_entries() -> None:
    imp = {"storage": "cephfs", "content": "import", "dir": "/mnt/pve/cephfs/import"}
    iso = {"storage": "local", "content": "iso", "dir": "/var/lib/vz/template/iso"}
    assert deploy.image_entry(imp, {"volid": "cephfs:import/deb12.qcow2", "size": 5}) == {
        "name": "deb12.qcow2",
        "storage": "cephfs",
        "size": 5,
        "source": "cephfs:import/deb12.qcow2",
        "via": "volume",
    }
    entry = deploy.image_entry(iso, {"volid": "local:iso/jammy.img"})
    assert entry and entry["source"] == "/var/lib/vz/template/iso/jammy.img"
    assert entry["via"] == "path"
    assert deploy.image_entry(iso, {"volid": "local:iso/debian.iso"}) is None
    assert deploy.image_entry({**iso, "dir": None}, {"volid": "local:iso/a.img"}) is None
