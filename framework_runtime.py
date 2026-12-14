"""MaaFW-only device queries and a process-exclusive device lease."""
import ctypes
import json
import os
from contextlib import ExitStack
from pathlib import Path
import re

from maa.define import MaaBool, MaaControllerHandle, MaaCtrlId, MaaStringBufferHandle
from maa.library import Library

TARGET_DISPLAY = {"width": 720, "height": 1280, "dpi": 320}

class EnvironmentMismatch(RuntimeError):
    pass


def enable_framework_shell():
    """Repair missing ctypes declarations in maafw 5.12.3, without replacing its API.

    Native declarations: MaaCtrlId(MaaController*, const char*, int64_t),
    MaaBool(const MaaController*, MaaStringBuffer*). No external ADB process.
    """
    lib = Library.framework()
    if lib.MaaControllerPostShell.argtypes is None:
        if Library.version() != "v5.12.3":
            raise EnvironmentMismatch("Unverified MaaFW shell binding version; confirmation required")
        lib.MaaControllerPostShell.argtypes = [MaaControllerHandle, ctypes.c_char_p, ctypes.c_int64]
        lib.MaaControllerPostShell.restype = MaaCtrlId
    if lib.MaaControllerGetShellOutput.argtypes is None:
        if Library.version() != "v5.12.3":
            raise EnvironmentMismatch("Unverified MaaFW shell output binding version")
        lib.MaaControllerGetShellOutput.argtypes = [MaaControllerHandle, MaaStringBufferHandle]
        lib.MaaControllerGetShellOutput.restype = MaaBool


def parse_display(size_output, density_output=None):
    if density_output is None:
        density_output = size_output
    sizes = re.findall(r"(?:Physical|Override) size:\s*(\d+)x(\d+)", size_output)
    densities = re.findall(r"(?:Physical|Override) density:\s*(\d+)", density_output)
    if not sizes or not densities:
        raise EnvironmentMismatch("MaaFW could not verify internal display settings")
    width, height = map(int, sizes[-1])
    dpi = int(densities[-1])
    return {"width": width, "height": height, "dpi": dpi}


def require_target_display(display):
    if display != TARGET_DISPLAY:
        raise EnvironmentMismatch(
            f"Internal display is {display['width']}x{display['height']} / DPI {display['dpi']}; "
            "requires base 720x1280 / DPI 320, with the game rotated to landscape 1280x720. No input sent."
        )


class DeviceLease:
    """Cooperating application processes share a Windows file lock; not a UI lock."""
    def __init__(self, directory, address):
        import msvcrt
        Path(directory).mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^a-zA-Z0-9_.-]", "_", address)
        self.locked = False
        # msvcrt.locking uses the OS file offset; buffering can lock a different byte.
        self.stream = (Path(directory) / f"device-{safe}.lock").open("a+b", buffering=0)
        self.stream.seek(0)
        try:
            msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
            self.locked = True
        except OSError:
            self.stream.close()
            raise EnvironmentMismatch(f"Device already leased: {address}")
        self.stream.seek(0)
        self.stream.truncate()
        self.stream.write(json.dumps({"pid": os.getpid(), "address": address}).encode())
        self.stream.flush()

    def close(self):
        if not self.stream.closed:
            import msvcrt
            try:
                if self.locked:
                    self.stream.seek(0)
                    msvcrt.locking(self.stream.fileno(), msvcrt.LK_UNLCK, 1)
            finally:
                self.stream.close()
                self.locked = False

    def __del__(self):
        if hasattr(self, "stream"):
            self.close()


class AndroidDeviceLease:
    """Both an installed copy and an older CLI must see the device as busy."""
    def __init__(self, runs_directory, address):
        self.locked = False
        shared = Path(os.environ['LOCALAPPDATA']) / 'LangrisserAssistant' / 'locks'
        directories = dict.fromkeys((shared.resolve(), Path(runs_directory).resolve()))
        with ExitStack() as acquired:
            for directory in directories:
                lease = DeviceLease(directory, address)
                acquired.callback(lease.close)
            self._leases = acquired.pop_all()
        self.locked = True

    def close(self):
        self.locked = False
        self._leases.close()
