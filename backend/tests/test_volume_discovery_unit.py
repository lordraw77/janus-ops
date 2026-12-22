"""Discovery proposes a check for each external volume the agent reports (mount.up)."""

import uuid

from janus_ops.monitoring.router import _suggest


def test_discovery_proposes_a_check_for_each_external_volume() -> None:
    found = _suggest(uuid.uuid4(), True, None, [], None, ["/mnt/nas"])
    volume = next(s.check for s in found if s.check.name == "Volume /mnt/nas mounted")
    assert (volume.params["metric"], volume.params["labels"]) == ("mount.up", {"mount": "/mnt/nas"})
    assert (volume.comparison, volume.crit_threshold) == ("lt", 1)
