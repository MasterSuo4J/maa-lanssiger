"""Stable device selection. A native window handle belongs to a single session."""

WINDOWS_DEVICE_ID = "windows:Langrisser"


def is_windows_client(nav):
    return getattr(nav, "config", {}).get("address") == WINDOWS_DEVICE_ID
