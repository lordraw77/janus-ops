"""Deploying a cloud-init VM on Proxmox: the pure parts (sizes, cloud-init, images, storage).

The router (`router.py`) talks to the API; everything that can be decided without it lives here
so it is unit tested: "16GB" -> MiB, the ipconfig0 line, which files are bootable cloud images and
which of them the configured path (JANUS_PVE_IMAGES_PATH) allows, and which storages can hold a
VM disk (Ceph RBD included).
"""

import ipaddress
import math
import re
from typing import Any
from urllib.parse import quote

IMAGE_EXTENSIONS = (".qcow2", ".img", ".raw", ".vmdk")
DISK_STORAGE_TYPES_CEPH = {"rbd"}  # holds VM disks; cephfs holds files only
SIZE = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*([a-zA-Z]*)\s*$")
UNIT_MIB = {"": 1024, "m": 1, "mb": 1, "mib": 1, "g": 1024, "gb": 1024, "gib": 1024}  # bare = GB
UNIT_MIB |= {"t": 1024 * 1024, "tb": 1024 * 1024, "tib": 1024 * 1024}
MIN_RAM_MB, MAX_RAM_MB = 128, 4 * 1024 * 1024
MIN_DISK_GB, MAX_DISK_GB = 1, 65536


class DeployError(ValueError):
    """`code` is an api.ts message key."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def size_mib(text: str, code: str) -> int:
    """ "1gb", "16 GB", "512mb", "1.5g", "16" (= GB) -> MiB."""
    m = SIZE.match(text or "")
    unit = (m.group(2) if m else "").lower()
    if not m or unit not in UNIT_MIB:
        raise DeployError(code)
    return round(float(m.group(1).replace(",", ".")) * UNIT_MIB[unit])


def ram_mb(text: str) -> int:
    value = size_mib(text, "invalid_ram")
    if not MIN_RAM_MB <= value <= MAX_RAM_MB:
        raise DeployError("invalid_ram")
    return value


def disk_gb(text: str) -> int:
    """Whole GiB, rounded up: that is the unit of the PVE resize call."""
    value = math.ceil(size_mib(text, "invalid_disk") / 1024)
    if not MIN_DISK_GB <= value <= MAX_DISK_GB:
        raise DeployError("invalid_disk")
    return value


def config_size_mib(volume: str | None) -> int | None:
    """MiB from a disk line such as "ceph:vm-100-disk-0,discard=on,size=3584M"."""
    m = re.search(r"(?:^|,)size=(\d+)([KMGT]?)", volume or "")
    if not m:
        return None
    factor = {"K": 1 / 1024, "": 1 / (1024 * 1024), "M": 1, "G": 1024, "T": 1024 * 1024}
    return math.ceil(int(m.group(1)) * factor[m.group(2)])


def ipconfig(ip: str, gateway: str | None) -> str:
    """`ipconfig0` of the cloud-init drive: "dhcp" or an address with prefix (default /24)."""
    value = (ip or "").strip().lower()
    if value in ("", "dhcp"):
        return "ip=dhcp"
    try:
        iface = ipaddress.ip_interface(value if "/" in value else f"{value}/24")
    except ValueError:
        raise DeployError("invalid_ip") from None
    if iface.version != 4 or iface.ip == iface.network.network_address:
        raise DeployError("invalid_ip")
    out = f"ip={iface.with_prefixlen}"
    if gateway and gateway.strip():
        try:
            gw = ipaddress.ip_address(gateway.strip())
        except ValueError:
            raise DeployError("invalid_gateway") from None
        if gw not in iface.network or gw == iface.ip:
            raise DeployError("invalid_gateway")
        out += f",gw={gw}"
    return out


def cloudinit(
    user: str | None,
    password: str | None,
    ssh_keys: str | None,
    ip: str,
    gateway: str | None,
    dns: str | None,
) -> dict[str, Any]:
    """Cloud-init fields of the VM config. SSH keys are URL-encoded, as PVE wants them."""
    out: dict[str, Any] = {"ipconfig0": ipconfig(ip, gateway)}
    if user:
        out["ciuser"] = user
    if password:
        out["cipassword"] = password
    keys = "\n".join(k.strip() for k in (ssh_keys or "").splitlines() if k.strip())
    if keys:
        if not re.match(r"^(ssh-|ecdsa-|sk-)", keys):
            raise DeployError("invalid_ssh_key")
        out["sshkeys"] = quote(keys, safe="")
    if dns and dns.strip():
        servers = []
        for item in re.split(r"[\s,;]+", dns.strip()):
            try:
                servers.append(str(ipaddress.ip_address(item)))
            except ValueError:
                raise DeployError("invalid_dns") from None
        out["nameserver"] = " ".join(servers)
    return out


# ---------------------------------------------------------------- storage


def storage_kind(plugintype: str | None) -> str:
    return "ceph" if plugintype in DISK_STORAGE_TYPES_CEPH else (plugintype or "")


def disk_storages(resources: list[dict[str, Any]], node: str) -> list[dict[str, Any]]:
    """Storages of `node` that can hold VM disks and the cloud-init drive (content "images")."""
    out = []
    for r in resources:
        content = (r.get("content") or "").split(",")
        if r.get("type") != "storage" or r.get("node") != node or "images" not in content:
            continue
        if r.get("status") != "available":
            continue
        total, used = r.get("maxdisk") or 0, r.get("disk") or 0
        out.append(
            {
                "storage": r.get("storage"),
                "type": r.get("plugintype"),
                "kind": storage_kind(r.get("plugintype")),
                "ceph": r.get("plugintype") in DISK_STORAGE_TYPES_CEPH,
                "shared": bool(r.get("shared")),
                "total": total,
                "avail": max(total - used, 0),
            }
        )
    return sorted(out, key=lambda s: (-s["ceph"], -s["avail"]))  # Ceph first, then most free


MOUNTED_BY_PVE = {"cifs", "nfs", "cephfs", "glusterfs"}  # no `path` in the config: /mnt/pve/<id>


def storage_base(storage: str, plugintype: str | None, config: dict[str, Any]) -> str | None:
    """Directory of a storage on the node: `path` for a directory storage, /mnt/pve/<id> for the
    network file systems PVE mounts itself, None for block storage."""
    if config.get("path"):
        return str(config["path"]).rstrip("/")
    return f"/mnt/pve/{storage}" if plugintype in MOUNTED_BY_PVE else None


def image_storages(
    resources: list[dict[str, Any]], configs: dict[str, dict[str, Any]], node: str
) -> list[dict[str, Any]]:
    """Storages of `node` with content "import" or "iso" (where cloud images are kept).

    `configs` is GET /storage by id: a directory storage has `path`. Each result says the
    content type to list and the directory the files are in on the node.
    """
    out = []
    for r in resources:
        content = (r.get("content") or "").split(",")
        if r.get("type") != "storage" or r.get("node") != node or r.get("status") != "available":
            continue
        name = r.get("storage") or ""
        base = storage_base(name, r.get("plugintype"), configs.get(name, {}))
        for ctype, sub in (("import", "import"), ("iso", "template/iso")):
            if ctype in content:
                out.append(
                    {
                        "storage": r["storage"],
                        "content": ctype,
                        "base": base or None,
                        "dir": f"{base}/{sub}" if base else None,
                    }
                )
    return out


def snippet_storages(
    resources: list[dict[str, Any]], configs: dict[str, dict[str, Any]], node: str
) -> list[dict[str, Any]]:
    """Storages of `node` that can hold cloud-init snippets, with their directory on the node.

    The API cannot upload snippets, so Janus-Ops writes the file there over SFTP: a storage
    whose directory is unknown cannot be used."""
    out = []
    for r in resources:
        content = (r.get("content") or "").split(",")
        if r.get("type") != "storage" or r.get("node") != node or "snippets" not in content:
            continue
        name = r.get("storage") or ""
        base = storage_base(name, r.get("plugintype"), configs.get(name, {}))
        if r.get("status") == "available" and base:
            out.append({"storage": name, "shared": bool(r.get("shared")), "base": base})
    return sorted(out, key=lambda s: (not s["shared"], s["storage"]))


def path_allows(images_path: str | None, store: dict[str, Any]) -> bool:
    """True when the configured path is this storage's base or the folder the images are in."""
    if not images_path:
        return True
    want = images_path.rstrip("/")
    return want in (store.get("base"), store.get("dir")) if store.get("base") else False


def is_image(name: str) -> bool:
    return name.lower().endswith(IMAGE_EXTENSIONS)


def image_entry(store: dict[str, Any], item: dict[str, Any]) -> dict[str, Any] | None:
    """One file of a storage as a bootable source for `import-from`, or None.

    Storage content "import" gives a volume id that any user with the privilege can use; files
    in "iso" can only be reached by their absolute path, which PVE accepts for root@pam alone.
    """
    volid = str(item.get("volid") or "")
    name = volid.split("/", 1)[-1] if "/" in volid else volid.split(":", 1)[-1]
    if not name or not is_image(name):
        return None
    if store["content"] == "import":
        return {
            "name": name,
            "storage": store["storage"],
            "size": item.get("size"),
            "source": volid,
            "via": "volume",
        }
    if not store.get("dir"):
        return None
    return {
        "name": name,
        "storage": store["storage"],
        "size": item.get("size"),
        "source": f"{store['dir']}/{name}",
        "via": "path",
    }
