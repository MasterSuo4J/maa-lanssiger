"""Install the pinned MaaCommonAssets models, leaving verified files in place."""
import hashlib
import json
from pathlib import Path
import time
from urllib.request import urlopen


OCR = Path(__file__).resolve().parent / "resource/model/ocr"


def matches(data, info):
    return len(data) == info["bytes"] and hashlib.sha256(data).hexdigest() == info["sha256"]


def install():
    manifest = json.loads((OCR / "manifest.json").read_bytes())
    for name, info in manifest["files"].items():
        path = OCR / name
        if path.is_file() and matches(path.read_bytes(), info):
            print(f"{name} OK")
            continue
        print(f"Downloading {name}...", flush=True)
        for attempt in range(3):
            try:
                with urlopen(info["source"], timeout=60) as response:
                    data = response.read(info["bytes"] + 1)
                if not matches(data, info):
                    raise ValueError(f"Invalid size or SHA-256 for {name}")
                break
            except (OSError, ValueError):
                if attempt == 2:
                    raise
                time.sleep(attempt + 1)
        temporary = path.with_suffix(path.suffix + ".part")
        temporary.write_bytes(data)
        temporary.replace(path)
        print(f"{name} OK")


if __name__ == "__main__":
    install()
