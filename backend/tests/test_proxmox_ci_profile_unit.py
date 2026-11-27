"""Cloud-init profiles: rendering for both OS families and recognising an uploaded file."""

import pytest
import yaml

from janus_ops.proxmox import ci_profile as cp
from janus_ops.proxmox.ci_profile import Blocks, ProfileError

CERT = (
    "-----BEGIN CERTIFICATE-----\nMIIDkjCCAnqgAwIBAgIQYh7PD8WR0TDUDVENFkFmfDANBgkq\n"
    "hkiG9w0BAQsFADBP\n-----END CERTIFICATE-----"
)
PROXY = "http://ep.example.net:80"
NO = "localhost,127.0.0.1,.local,10.10.0.0/21"

ROCKY = f"""#cloud-config
ssh_pwauth: true
chpasswd:
  expire: false
users:
  - name: supporto
    password: "not-stored"
    sudo: ALL=(ALL) NOPASSWD:ALL
    groups: wheel
write_files:
  - path: /etc/environment
    permissions: '0644'
    content: |
      HTTP_PROXY={PROXY}
      HTTPS_PROXY={PROXY}
      NO_PROXY={NO}
      http_proxy={PROXY}
  - path: /etc/profile.d/proxy.sh
    permissions: '0644'
    content: |
      export HTTP_PROXY={PROXY}
  - path: /etc/systemd/system.conf.d/proxy.conf
    permissions: '0644'
    content: |
      [Manager]
      DefaultEnvironment="HTTP_PROXY={PROXY}" "NO_PROXY={NO}"
  - path: /etc/motd
    content: hello
runcmd:
  - localectl set-keymap it
  - localectl set-x11-keymap it
  - |
    for c in $(nmcli -t -f NAME,DEVICE con show --active | awk -F: '$2!=""{{print $1}}'); do
      nmcli con mod "$c" ipv4.dns "10.10.6.7 10.10.1.184" ipv4.ignore-auto-dns yes
      nmcli con up "$c"
    done
  - grep -q '^proxy=' /etc/dnf/dnf.conf || echo "proxy={PROXY}" >> /etc/dnf/dnf.conf
  - update-ca-trust extract
  - echo "PasswordAuthentication yes" > /etc/ssh/sshd_config.d/99-custom-allow-pass.conf
  - systemctl restart sshd
  - touch /root/marker
ca_certs:
  trusted:
    - |
      {CERT.replace(chr(10), chr(10) + "      ")}
"""

UBUNTU = f"""#cloud-config
keyboard:
  layout: it
ssh_pwauth: true
write_files:
  - path: /etc/sudoers.d/supporto-nopasswd
    content: |
      supporto ALL=(ALL) NOPASSWD:ALL
    permissions: '0440'
  - path: /etc/systemd/resolved.conf.d/10-dns.conf
    content: |
      [Resolve]
      DNS=10.10.6.7 10.10.1.184
      DNSSEC=no
  - path: /etc/environment
    append: true
    content: |
      HTTP_PROXY={PROXY}
      NO_PROXY={NO}
  - path: /etc/apt/apt.conf.d/95proxy
    content: |
      Acquire::http::Proxy "{PROXY}";
runcmd:
  - systemctl restart systemd-resolved || true
  - update-ca-certificates
  - systemctl restart ssh || systemctl restart sshd
packages:
  - htop
"""


def test_rocky_file_is_recognised_and_the_rest_kept() -> None:
    got = cp.parse_yaml(ROCKY)
    b = got["blocks"]
    assert got["family"] == "rhel"
    assert b["ssh_password"]["enabled"] and b["sudo"]["enabled"]
    assert b["keyboard"] == {"enabled": True, "layout": "it"}
    assert b["dns"] == {"enabled": True, "servers": ["10.10.6.7", "10.10.1.184"]}
    assert b["proxy"] == {"enabled": True, "url": PROXY, "no_proxy": NO}
    assert b["ca_certs"]["enabled"] and b["ca_certs"]["certs"] == [CERT]
    assert [f["path"] for f in b["custom"]["write_files"]] == ["/etc/motd"]
    assert b["custom"]["runcmd"] == ["touch /root/marker"]
    assert any(n.startswith("users: dropped") for n in got["notes"])
    assert "not-stored" not in yaml.safe_dump(got)  # the password stays out


def test_ubuntu_file_is_recognised() -> None:
    got = cp.parse_yaml(UBUNTU)
    b = got["blocks"]
    assert got["family"] == "debian"
    assert b["sudo"]["enabled"] and b["ssh_password"]["enabled"]
    assert b["keyboard"]["layout"] == "it"
    assert b["dns"]["servers"] == ["10.10.6.7", "10.10.1.184"]
    assert b["proxy"]["url"] == PROXY and b["proxy"]["no_proxy"] == NO
    assert b["custom"]["extra"] == {"packages": ["htop"]}
    assert b["custom"]["write_files"] == []


@pytest.mark.parametrize("source", [ROCKY, UBUNTU])
def test_render_after_parse_keeps_the_meaning(source: str) -> None:
    got = cp.parse_yaml(source)
    out = cp.render(Blocks.model_validate(got["blocks"]), got["family"], "ops")
    assert out and out.startswith("#cloud-config\n")
    doc = yaml.safe_load(out)
    assert doc["ssh_pwauth"] is True
    paths = {f["path"] for f in doc["write_files"]}
    assert "/etc/sudoers.d/90-janus-ops" in paths and "/etc/profile.d/proxy.sh" in paths
    sudoers = next(f for f in doc["write_files"] if f["path"].startswith("/etc/sudoers.d"))
    assert sudoers["content"] == "ops ALL=(ALL) NOPASSWD:ALL\n" and sudoers["permissions"] == "0440"
    again = cp.parse_yaml(out)
    for name in ("ssh_password", "keyboard", "dns", "proxy", "ca_certs"):
        assert again["blocks"][name] == got["blocks"][name], name
    assert again["blocks"]["sudo"]["enabled"]


def test_families_differ_where_they_must() -> None:
    blocks = Blocks.model_validate(
        {
            "keyboard": {"enabled": True, "layout": "it"},
            "dns": {"enabled": True, "servers": ["1.1.1.1"]},
            "proxy": {"enabled": True, "url": PROXY},
        }
    )
    deb = yaml.safe_load(cp.render(blocks, "debian") or "")
    rh = yaml.safe_load(cp.render(blocks, "rhel") or "")
    assert deb["keyboard"] == {"layout": "it"} and "keyboard" not in rh
    assert any("resolved" in f["path"] for f in deb["write_files"])
    assert any("apt" in f["path"] for f in deb["write_files"])
    assert any("nmcli" in c for c in rh["runcmd"])
    dnf = next(f for f in rh["write_files"] if f["path"] == "/etc/dnf/dnf.conf")
    assert dnf["content"] == f"proxy={PROXY}\n" and dnf["append"] is True
    assert not any("resolved" in f["path"] for f in rh["write_files"])


def test_nothing_enabled_renders_nothing_and_switches_apply_per_vm() -> None:
    blocks = Blocks.model_validate({"proxy": {"enabled": True, "url": PROXY}})
    assert cp.render(Blocks(), "debian") is None
    off = cp.with_switches(blocks, {"proxy": False})
    assert cp.render(off, "debian") is None
    on = cp.with_switches(Blocks(), {"ssh_password": True})
    assert on.enabled() == ["ssh_password"]
    with pytest.raises(ProfileError):
        cp.with_switches(blocks, {"nope": True})


def test_sudo_needs_a_valid_user() -> None:
    blocks = Blocks.model_validate({"sudo": {"enabled": True}})
    for user in (None, "", "Bad User", "a;b"):
        with pytest.raises(ProfileError) as exc:
            cp.render(blocks, "debian", user)
        assert exc.value.code == "ci_user_required"


@pytest.mark.parametrize(
    "data",
    [
        {"proxy": {"enabled": True, "url": "http://u:p@h:80"}},
        {"proxy": {"url": "http://h$(id)"}},
        {"proxy": {"no_proxy": "a; rm -rf /"}},
        {"dns": {"servers": ["dns.example"]}},
        {"keyboard": {"layout": "it; reboot"}},
        {"ca_certs": {"certs": ["not a certificate"]}},
        {"custom": {"extra": {"users": []}}},
        {"custom": {"write_files": [{"path": "relative"}]}},
    ],
)
def test_hostile_or_malformed_values_are_refused(data: dict) -> None:
    with pytest.raises(ValueError):
        Blocks.model_validate(data)


@pytest.mark.parametrize(
    "text", ["- a\n- b", "just text", "a: [", "x: !!python/object:os.system y"]
)
def test_bad_yaml_is_refused(text: str) -> None:
    with pytest.raises(ProfileError):
        cp.parse_yaml(text)


def test_dnf_proxy_is_a_file_so_it_exists_before_the_package_upgrade() -> None:
    """runcmd runs after package_upgrade (which Proxmox turns on): a proxy set there is too late."""
    out = cp.render(Blocks.model_validate({"proxy": {"enabled": True, "url": PROXY}}), "rhel")
    doc = yaml.safe_load(out or "")
    assert "dnf" not in " ".join(doc.get("runcmd", []))
    assert any(f["path"] == "/etc/dnf/dnf.conf" for f in doc["write_files"])
    assert cp.parse_yaml(out or "")["blocks"]["proxy"]["url"] == PROXY  # and it reads back


def test_guest_agent_block() -> None:
    blocks = Blocks.model_validate({"guest_agent": {"enabled": True}})
    for family in ("debian", "rhel"):
        doc = yaml.safe_load(cp.render(blocks, family) or "")
        assert doc["packages"] == ["qemu-guest-agent"]
        assert any("qemu-guest-agent" in c for c in doc["runcmd"])
    # next to the packages of the custom block, without losing either
    both = Blocks.model_validate(
        {
            "guest_agent": {"enabled": True},
            "custom": {"enabled": True, "extra": {"packages": ["htop"]}},
        }
    )
    assert yaml.safe_load(cp.render(both, "debian") or "")["packages"] == [
        "qemu-guest-agent",
        "htop",
    ]
    # an uploaded file that installs it turns the block on
    got = cp.parse_yaml(
        "packages: [htop, qemu-guest-agent]\nruncmd:\n  - systemctl enable --now qemu-guest-agent\n"
    )
    assert got["blocks"]["guest_agent"]["enabled"]
    assert got["blocks"]["custom"]["extra"] == {"packages": ["htop"]}
    assert got["blocks"]["custom"]["runcmd"] == []


def test_a_profile_saved_before_a_block_existed_gets_its_default() -> None:
    old = {"sudo": {"enabled": True}}  # as stored by 0.16.0, without guest_agent
    blocks = Blocks.model_validate(old)
    assert blocks.guest_agent.enabled is False and blocks.enabled() == ["sudo"]
