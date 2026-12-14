"""Atomic presets and durable, append-only UI events; no device dependencies."""
from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
import time
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]


def now():
    return datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def read_config():
    """Keep the user-selected ADB path separate from the versioned defaults."""
    path = ROOT / "config.json"
    return read_json(path if path.exists() else ROOT / "config.example.json")


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf8", dir=path.parent,
                                         prefix=".ui-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        # Windows readers/scanners can briefly hold a handle without delete
        # sharing. Retry publication of this same fsynced file, never rewrite
        # the destination in place or replay the completed game operation.
        delays = (0.02, 0.05, 0.1, 0.2, 0.4)
        for attempt in range(len(delays) + 1):
            try:
                os.replace(temporary, path)
                break
            except OSError as error:
                if getattr(error, "winerror", None) not in (5, 32, 33) or attempt == len(delays):
                    raise
                time.sleep(delays[attempt])
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def append_event(path, event, **data):
    row = dict(time=now(), event=event, **data)
    with Path(path).open("ab", buffering=0) as stream:
        raw = (json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n").encode("utf8")
        if stream.write(raw) != len(raw):
            raise OSError("UI event short write")
        os.fsync(stream.fileno())
    return row
