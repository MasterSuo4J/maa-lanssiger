"""Verify runtime assets and the provenance of archived capture PNGs."""
import hashlib
import json
from pathlib import Path
import re


MANIFEST = "capture-provenance.json"
_UNSPECIFIED = object()


def asset_matches(root, path, expected=_UNSPECIFIED):
    """Prefer an actual file. A release can attest only a missing historical PNG."""
    path = Path(path)
    if path.is_file():
        return expected is _UNSPECIFIED or hashlib.sha256(path.read_bytes()).hexdigest() == expected
    if path.suffix.lower() != ".png":
        return False
    root = Path(root)
    try:
        relative = path.resolve().relative_to((root / "runs").resolve())
        records = json.loads((root / MANIFEST).read_text(encoding="utf-8"))
        verified = records["captures"]["runs/" + relative.as_posix()]
    except (ValueError, OSError, KeyError, TypeError):
        return False
    return (isinstance(verified, str) and re.fullmatch(r"[0-9a-f]{64}", verified) is not None
            and (expected is _UNSPECIFIED or verified == expected))
