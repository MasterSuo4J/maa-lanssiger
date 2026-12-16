"""Verify runtime assets and the provenance of archived capture PNGs."""
import hashlib
import json
from pathlib import Path
import re


MANIFEST = "capture-provenance.json"
_UNSPECIFIED = object()


class ProvenanceScan:
    """Share path lookups and the capture index only within a catalog read."""

    def __init__(self):
        self._paths = {}
        self._captures = {}

    def resolve(self, path):
        # The manifest keys preserve spelling, even on Windows.
        key = str(path)
        if key not in self._paths:
            self._paths[key] = path.resolve()
        return self._paths[key]

    def captures(self, root):
        key = str(root)
        if key not in self._captures:
            records = json.loads((root / MANIFEST).read_text(encoding="utf-8"))
            self._captures[key] = records["captures"]
        return self._captures[key]


def asset_matches(root, path, expected=_UNSPECIFIED, *, scan=None):
    """Prefer an actual file. A release can attest only a missing historical PNG."""
    path = Path(path)
    if path.is_file():
        return expected is _UNSPECIFIED or hashlib.sha256(path.read_bytes()).hexdigest() == expected
    if path.suffix.lower() != ".png":
        return False
    root = Path(root)
    if scan is None:
        scan = ProvenanceScan()
    try:
        relative = scan.resolve(path).relative_to(scan.resolve(root / "runs"))
        verified = scan.captures(root)["runs/" + relative.as_posix()]
    except (ValueError, OSError, KeyError, TypeError):
        return False
    return (isinstance(verified, str) and re.fullmatch(r"[0-9a-f]{64}", verified) is not None
            and (expected is _UNSPECIFIED or verified == expected))
