"""MAC vendor lookup from the IEEE MA-L registry shipped with the package (`oui.tsv`).

The file has one `PREFIX<TAB>organisation` line per assignment (prefix = the first three bytes in
upper case hex, no separators). To refresh it, download https://standards-oui.ieee.org/oui/oui.csv
and keep the MA-L rows. Smaller blocks (MA-M, MA-S) are not included: those MACs show no vendor.
A locally administered address (second bit of the first byte set) is a random or virtual MAC, as
phones use for privacy, and has no vendor by definition.
"""

from functools import lru_cache
from pathlib import Path

_FILE = Path(__file__).with_name("oui.tsv")


@lru_cache(maxsize=1)
def _table() -> dict[str, str]:
    table: dict[str, str] = {}
    try:
        with _FILE.open(encoding="utf-8") as fh:
            for line in fh:
                prefix, _, name = line.rstrip("\n").partition("\t")
                if name:
                    table[prefix] = name
    except OSError:
        pass  # without the file the page just shows no vendor
    return table


def is_random(mac: str) -> bool:
    try:
        return bool(int(mac[:2], 16) & 0x02)
    except ValueError:
        return False


def vendor(mac: str) -> str | None:
    """The organisation that was assigned the MAC's prefix, None if unknown or a random MAC."""
    clean = mac.replace(":", "").replace("-", "").upper()
    if len(clean) != 12 or is_random(mac):
        return None
    return _table().get(clean[:6])
