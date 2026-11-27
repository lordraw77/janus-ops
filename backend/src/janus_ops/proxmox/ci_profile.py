"""Cloud-init profiles: what a VM gets on top of the user, password, keys and network that
Proxmox itself writes (`ciuser`, `cipassword`, `sshkeys`, `ipconfig0`).

A profile is a set of blocks, each with an on/off switch: sudo without password, SSH with
password, keyboard, DNS, proxy, CA certificates and a free "custom" part. `render` turns the
enabled blocks into a `#cloud-config` document for one OS family (the two differ in DNS, package
manager proxy, keyboard and certificate tools); `parse_yaml` goes the other way, so a file that
is already in use can be uploaded and recognised. Everything the parser does not recognise is
kept in the custom block, never lost. The YAML is always produced by a serializer from validated
data, never by pasting text together, so no value can break out of its place.

Passwords are not part of a profile: an uploaded `users` section is dropped and reported.
"""

import ipaddress
import re
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator

Family = Literal["debian", "rhel"]
HEADER = "#cloud-config\n"
MAX_YAML_BYTES = 256 * 1024
USER = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
PROXY_URL = re.compile(
    r"^https?://[A-Za-z0-9._-]+(:\d{1,5})?/?$"
)  # no credentials: it lands in shell files
NO_PROXY = re.compile(r"^[A-Za-z0-9._,:/*-]{0,500}$")
KEYMAP = re.compile(r"^[a-z0-9_-]{2,20}$")
PEM = re.compile(r"^-----BEGIN CERTIFICATE-----\n[A-Za-z0-9+/=\n]+\n-----END CERTIFICATE-----$")
FORBIDDEN_EXTRA = {
    "users", "user", "password", "chpasswd", "ssh_pwauth", "ca_certs", "keyboard",
    "write_files", "runcmd", "ssh_authorized_keys", "hostname", "fqdn", "bootcmd",
}  # fmt: skip
BLOCK_NAMES = (
    "sudo",
    "ssh_password",
    "guest_agent",
    "keyboard",
    "dns",
    "proxy",
    "ca_certs",
    "custom",
)


class ProfileError(ValueError):
    """`code` is an api.ts message key."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code if not detail else f"{code}: {detail}")
        self.code, self.detail = code, detail


class Sudo(BaseModel):
    enabled: bool = False


class SshPassword(BaseModel):
    enabled: bool = False


class GuestAgent(BaseModel):
    enabled: bool = False


class Keyboard(BaseModel):
    enabled: bool = False
    layout: str = "it"

    @field_validator("layout")
    @classmethod
    def _layout(cls, v: str) -> str:
        if not KEYMAP.match(v):
            raise ValueError("invalid_keyboard")
        return v


class Dns(BaseModel):
    enabled: bool = False
    servers: list[str] = Field(default_factory=list, max_length=6)

    @field_validator("servers")
    @classmethod
    def _servers(cls, v: list[str]) -> list[str]:
        try:
            return [str(ipaddress.ip_address(s.strip())) for s in v]
        except ValueError:
            raise ValueError("invalid_dns") from None


class Proxy(BaseModel):
    enabled: bool = False
    url: str = ""
    no_proxy: str = ""

    @field_validator("url")
    @classmethod
    def _url(cls, v: str) -> str:
        if v and not PROXY_URL.match(v):
            raise ValueError("invalid_proxy")
        return v.rstrip("/")

    @field_validator("no_proxy")
    @classmethod
    def _no_proxy(cls, v: str) -> str:
        if not NO_PROXY.match(v):
            raise ValueError("invalid_proxy")
        return v


class CaCerts(BaseModel):
    enabled: bool = False
    certs: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("certs")
    @classmethod
    def _certs(cls, v: list[str]) -> list[str]:
        out = [c.strip().replace("\r\n", "\n") for c in v if c.strip()]
        if any(not PEM.match(c) for c in out):
            raise ValueError("invalid_certificate")
        return out


class WriteFile(BaseModel):
    path: Annotated[str, Field(pattern=r"^/[A-Za-z0-9._/@+-]{1,300}$")]
    content: str = Field(default="", max_length=65536)
    permissions: str = Field(default="0644", pattern=r"^[0-7]{3,4}$")
    owner: str | None = Field(
        default=None, pattern=r"^[a-z_][a-z0-9_-]{0,31}(:[a-z_][a-z0-9_-]{0,31})?$"
    )
    append: bool = False


class Custom(BaseModel):
    enabled: bool = False
    write_files: list[WriteFile] = Field(default_factory=list, max_length=50)
    runcmd: list[Annotated[str, Field(max_length=4000)]] = Field(
        default_factory=list, max_length=100
    )
    extra: dict[str, Any] = Field(default_factory=dict)  # other top-level cloud-config keys

    @field_validator("extra")
    @classmethod
    def _extra(cls, v: dict[str, Any]) -> dict[str, Any]:
        if set(v) & FORBIDDEN_EXTRA:
            raise ValueError("forbidden_key")
        return v


class Blocks(BaseModel):
    sudo: Sudo = Field(default_factory=Sudo)
    ssh_password: SshPassword = Field(default_factory=SshPassword)
    guest_agent: GuestAgent = Field(default_factory=GuestAgent)
    keyboard: Keyboard = Field(default_factory=Keyboard)
    dns: Dns = Field(default_factory=Dns)
    proxy: Proxy = Field(default_factory=Proxy)
    ca_certs: CaCerts = Field(default_factory=CaCerts)
    custom: Custom = Field(default_factory=Custom)

    def enabled(self) -> list[str]:
        return [n for n in BLOCK_NAMES if getattr(self, n).enabled]


def with_switches(blocks: Blocks, switches: dict[str, bool]) -> Blocks:
    """The profile with some blocks turned on or off for one VM."""
    data = blocks.model_dump()
    for name, on in switches.items():
        if name not in BLOCK_NAMES:
            raise ProfileError("unknown_block", name)
        data[name]["enabled"] = bool(on)
    return Blocks.model_validate(data)


# ---------------------------------------------------------------- render


class _Dumper(yaml.SafeDumper):  # type: ignore[misc]
    """Several-line texts as `|` blocks, as a person would write them."""


def _block_text(dumper: yaml.SafeDumper, data: str) -> yaml.ScalarNode:
    return dumper.represent_scalar(
        "tag:yaml.org,2002:str", data, style="|" if "\n" in data else None
    )


_Dumper.add_representer(str, _block_text)


def _file(path: str, content: str, perm: str = "0644", append: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {"path": path, "permissions": perm, "content": content}
    if append:
        out["append"] = True
    return out


def _proxy_files(p: Proxy) -> list[dict[str, Any]]:
    pairs = [("HTTP_PROXY", p.url), ("HTTPS_PROXY", p.url)]
    if p.no_proxy:
        pairs.append(("NO_PROXY", p.no_proxy))
    lower = [(k.lower(), v) for k, v in pairs]
    env = "".join(f"{k}={v}\n" for k, v in pairs + lower)
    exports = "".join(f"export {k}={v}\n" for k, v in pairs)
    exports += "export http_proxy=$HTTP_PROXY https_proxy=$HTTPS_PROXY"
    exports += " no_proxy=$NO_PROXY\n" if p.no_proxy else "\n"
    systemd = " ".join(f'"{k}={v}"' for k, v in pairs)
    return [
        _file("/etc/environment", env, append=True),  # append: keep the PATH line of Debian
        _file("/etc/profile.d/proxy.sh", exports),
        _file(
            "/etc/systemd/system.conf.d/proxy.conf", f"[Manager]\nDefaultEnvironment={systemd}\n"
        ),
    ]


def render(blocks: Blocks, family: Family, user: str | None = None) -> str | None:
    """The cloud-config of the enabled blocks, or None when nothing is enabled."""
    if not blocks.enabled():
        return None
    doc: dict[str, Any] = {}
    files: list[dict[str, Any]] = []
    cmds: list[str] = []
    if blocks.sudo.enabled:
        if not user or not USER.match(user):
            raise ProfileError("ci_user_required")
        files.append(
            _file(f"/etc/sudoers.d/90-janus-{user}", f"{user} ALL=(ALL) NOPASSWD:ALL\n", "0440")
        )
    if blocks.ssh_password.enabled:
        doc["ssh_pwauth"] = True
        doc["chpasswd"] = {"expire": False}
        if family == "rhel":  # the image's drop-ins may still say no
            cmds.append(
                'echo "PasswordAuthentication yes"'
                " > /etc/ssh/sshd_config.d/99-janus-allow-pass.conf"
            )
        cmds.append("systemctl restart ssh || systemctl restart sshd")
    packages: list[str] = []
    if blocks.guest_agent.enabled:  # Proxmox asks for the agent (agent=1); cloud images lack it
        packages.append("qemu-guest-agent")
        cmds.append("systemctl enable --now qemu-guest-agent || systemctl start qemu-guest-agent")
    if blocks.keyboard.enabled:
        if family == "debian":
            doc["keyboard"] = {"layout": blocks.keyboard.layout}
        else:
            cmds += [f"localectl set-keymap {blocks.keyboard.layout}"]
            cmds += [f"localectl set-x11-keymap {blocks.keyboard.layout}"]
    if blocks.dns.enabled and blocks.dns.servers:
        servers = " ".join(blocks.dns.servers)
        if family == "debian":
            files.append(
                _file(
                    "/etc/systemd/resolved.conf.d/10-dns.conf",
                    f"[Resolve]\nDNS={servers}\nDNSSEC=no\n",
                )
            )
            cmds.append("systemctl restart systemd-resolved || true")
        else:  # Rocky and CentOS use NetworkManager, not systemd-resolved
            cmds.append(
                "for c in $(nmcli -t -f NAME,DEVICE con show --active"
                ' | awk -F: \'$2!="" && $2!="lo"{print $1}\'); do'
                f' nmcli con mod "$c" ipv4.dns "{servers}" ipv4.ignore-auto-dns yes;'
                ' nmcli con up "$c"; done'
            )
    if blocks.proxy.enabled and blocks.proxy.url:
        files += _proxy_files(blocks.proxy)
        if family == "debian":
            files.append(
                _file(
                    "/etc/apt/apt.conf.d/95proxy",
                    f'Acquire::http::Proxy "{blocks.proxy.url}";\n'
                    f'Acquire::https::Proxy "{blocks.proxy.url}";\n',
                )
            )
        else:  # a file, not a command: runcmd runs after the package upgrade, which needs the proxy
            files.append(_file("/etc/dnf/dnf.conf", f"proxy={blocks.proxy.url}\n", append=True))
    if blocks.ca_certs.enabled and blocks.ca_certs.certs:
        doc["ca_certs"] = {"trusted": list(blocks.ca_certs.certs)}  # the module runs update-ca-*
    if blocks.custom.enabled:
        c = blocks.custom
        for f in c.write_files:
            files.append(f.model_dump(exclude_none=True, exclude_defaults=True))
        cmds += c.runcmd
        doc.update(c.extra)
    if packages:
        have = doc.get("packages")
        doc["packages"] = packages + [
            p for p in (have if isinstance(have, list) else []) if p not in packages
        ]
    if files:
        doc["write_files"] = files
    if cmds:
        doc["runcmd"] = cmds
    if not doc:
        return None
    dumped: str = yaml.dump(doc, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=1000)
    return HEADER + dumped


# ---------------------------------------------------------------- parse an uploaded file


def _env_value(content: str, name: str) -> str | None:
    m = re.search(rf"^(?:export\s+)?{name}=(\S+)\s*$", content, re.M)
    return m.group(1).strip('"') if m else None


def parse_yaml(text: str) -> dict[str, Any]:
    """Recognise an existing cloud-config. Returns {blocks, family, notes}; what is not
    recognised is in blocks.custom, a `users` section is dropped (passwords stay out)."""
    if len(text.encode()) > MAX_YAML_BYTES:
        raise ProfileError("yaml_too_large")
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError:
        raise ProfileError("invalid_yaml") from None
    if not isinstance(doc, dict):
        raise ProfileError("invalid_yaml")

    b: dict[str, Any] = {n: {"enabled": False} for n in BLOCK_NAMES}
    notes: list[str] = []
    rhel = debian = 0
    custom_files: list[dict[str, Any]] = []
    custom_cmds: list[str] = []
    extra: dict[str, Any] = {}

    for key, value in doc.items():
        if key == "ssh_pwauth":
            b["ssh_password"]["enabled"] = bool(value)
        elif key == "chpasswd":
            notes.append("chpasswd: the password never expires is part of 'SSH with password'")
        elif key == "keyboard" and isinstance(value, dict) and value.get("layout"):
            b["keyboard"] = {"enabled": True, "layout": str(value["layout"])}
            debian += 1
        elif key == "ca_certs" and isinstance(value, dict):
            certs = value.get("trusted")
            if isinstance(certs, list):
                b["ca_certs"] = {"enabled": True, "certs": [str(c).strip() for c in certs]}
            rest = {k: v for k, v in value.items() if k != "trusted"}
            if rest:
                notes.append("ca_certs: options other than 'trusted' were dropped")
        elif key in ("users", "user", "password"):
            notes.append(f"{key}: dropped. Users and passwords are set in the deploy form")
            for u in value if isinstance(value, list) else []:
                if isinstance(u, dict) and "NOPASSWD" in str(u.get("sudo", "")):
                    b["sudo"]["enabled"] = True
        elif key in ("write_files", "runcmd"):
            continue  # below
        elif key in FORBIDDEN_EXTRA:
            notes.append(f"{key}: dropped")
        else:
            extra[key] = value

    for f in doc.get("write_files") or []:
        if not isinstance(f, dict) or not isinstance(f.get("path"), str):
            continue
        path, content = f["path"], str(f.get("content") or "")
        if path.startswith("/etc/sudoers.d/") and "NOPASSWD" in content:
            b["sudo"]["enabled"] = True
        elif path == "/etc/dnf/dnf.conf" and (m := re.search(r"^proxy=(\S+)\s*$", content, re.M)):
            b["proxy"]["enabled"] = True
            b["proxy"]["url"] = b["proxy"].get("url") or m.group(1)
            rhel += 1
        elif path.startswith("/etc/systemd/resolved.conf.d/") and (
            m := re.search(r"^DNS=(.+)$", content, re.M)
        ):
            b["dns"] = {"enabled": True, "servers": m.group(1).split()}
            debian += 1
        elif path in (
            "/etc/environment",
            "/etc/profile.d/proxy.sh",
            "/etc/apt/apt.conf.d/95proxy",
        ) or (path.startswith("/etc/systemd/system.conf.d/") and "PROXY" in content.upper()):
            url = _env_value(content, "HTTP_PROXY") or _env_value(content, "http_proxy")
            if url is None and (m := re.search(r'Acquire::http::Proxy "([^"]+)"', content)):
                url = m.group(1)
            if url is None and (m := re.search(r'HTTP_PROXY=([^"\s]+)', content)):
                url = m.group(1)
            if url:
                b["proxy"]["enabled"] = True
                b["proxy"]["url"] = url
                b["proxy"]["no_proxy"] = b["proxy"].get("no_proxy") or (
                    _env_value(content, "NO_PROXY") or _env_value(content, "no_proxy") or ""
                )
                if "apt" in path:
                    debian += 1
                continue
            custom_files.append(f)
        else:
            custom_files.append(f)

    for item in doc.get("runcmd") or []:
        cmd = " ".join(item) if isinstance(item, list) else str(item)
        if re.match(r"^localectl set-(x11-)?keymap\s+(\S+)", cmd):
            layout = cmd.split()[-1]
            b["keyboard"] = {"enabled": True, "layout": layout}
            rhel += 1
        elif "nmcli" in cmd and (m := re.search(r'ipv4\.dns\s+"([^"]+)"', cmd)):
            b["dns"] = {"enabled": True, "servers": m.group(1).split()}
            rhel += 1
        elif "/etc/dnf/dnf.conf" in cmd and (m := re.search(r"proxy=(\S+?)\"?\s*(>>|$)", cmd)):
            b["proxy"]["enabled"] = True
            b["proxy"]["url"] = b["proxy"].get("url") or m.group(1)
            rhel += 1
        elif re.match(r"^systemctl (enable|start|restart)\b.*\bqemu-guest-agent\b", cmd):
            b["guest_agent"]["enabled"] = True
        elif re.match(r"^(update-ca-trust|update-ca-certificates)\b", cmd):
            rhel += cmd.startswith("update-ca-trust")
            debian += cmd.startswith("update-ca-certificates")
        elif re.match(r"^systemctl restart (ssh|sshd|systemd-resolved)\b", cmd):
            continue  # added again when the block needs it
        elif "99-custom-allow-pass" in cmd or "PasswordAuthentication yes" in cmd:
            b["ssh_password"]["enabled"] = True
        else:
            custom_cmds.append(cmd)

    pkgs = extra.get("packages")
    if isinstance(pkgs, list) and "qemu-guest-agent" in pkgs:
        b["guest_agent"]["enabled"] = True
        extra["packages"] = [p for p in pkgs if p != "qemu-guest-agent"]
        if not extra["packages"]:
            del extra["packages"]
    if custom_files or custom_cmds or extra:
        b["custom"] = {
            "enabled": True,
            "write_files": custom_files,
            "runcmd": custom_cmds,
            "extra": extra,
        }
        notes.append("Some parts were not recognised and are kept in the Custom block")
    try:
        blocks = Blocks.model_validate(b)
    except ValueError as exc:
        raise ProfileError("invalid_profile", str(exc)[:200]) from None
    return {
        "blocks": blocks.model_dump(),
        "family": "rhel" if rhel > debian else "debian",
        "notes": notes,
    }
