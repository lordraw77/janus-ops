from janus_ops.inventory import oui
from janus_ops.inventory.lan import _vendor_label
from janus_ops.monitoring.notify import Message


def test_known_vendor_any_case_and_separator() -> None:
    assert oui.vendor("28:6f:b9:00:11:22") == oui.vendor("28-6F-B9-00-11-22")
    assert "Nokia" in (oui.vendor("28:6f:b9:00:11:22") or "")


def test_random_mac_has_no_vendor() -> None:
    assert oui.is_random("da:a1:19:00:00:01")
    assert oui.vendor("da:a1:19:00:00:01") is None
    assert _vendor_label("da:a1:19:00:00:01") == "random MAC"


def test_unknown_and_malformed() -> None:
    assert oui.vendor("not a mac") is None
    assert not oui.is_random("zz:00")
    assert _vendor_label("00:00:00:00:00:00") in ("unknown vendor", oui.vendor("00:00:00:00:00:00"))


def test_new_device_title() -> None:
    m = Message(event="lan_new", state="warn", node="Office", check="new device", output="x")
    assert m.title == "[NEW DEVICE] Office / new device"
