"""Start a new interactive assistant with Windows consent. No queue is transferred."""
import ctypes
from contextlib import closing
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


def configuration_digest(value):
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(canonical.encode('utf8')).hexdigest()


def needs_elevation():
    from shared.windows_client import Desktop, game_windows, windows_lease
    desktop = Desktop()
    if desktop.process(os.getpid())[1]:
        return False
    with closing(windows_lease()):
        matches = game_windows(desktop)
    return len(matches) == 1 and matches[0].elevated


def elevation_command(root, config_digest):
    root = Path(root).resolve()
    python = Path(sys.executable).resolve()
    if python == (root / 'runtime/python.exe').resolve():
        # Reenter the actual packaging launcher. It acquires active-version.lock
        # before starting Python and keeps it until that assistant exits.
        from shared.windows_client import Desktop
        launcher = os.environ.get('LANGRISSER_RELEASE_LAUNCHER')
        parent_image, _ = Desktop().process(os.getppid())
        if not launcher or parent_image.resolve() != Path(launcher).resolve() or not parent_image.is_file():
            raise RuntimeError('请从发行的“梦幻模拟战助手.exe”打开界面，以便提升时继续保护同一安装。')
        return parent_image, ['--data-dir', str(root.parent), '--permission-restart', config_digest]
    # Use the active interpreter environment (including venv) for source and ZIP.
    windowed = python.with_name('pythonw.exe')
    script = root / 'start_ui.pyw'
    if not script.is_file():
        raise FileNotFoundError(script)
    return windowed if windowed.is_file() else python, [str(script), '--permission-restart', config_digest]


class _ShellExecuteInfo(ctypes.Structure):
    _fields_ = [
        ('cbSize', wintypes.DWORD), ('fMask', wintypes.ULONG), ('hwnd', wintypes.HWND),
        ('lpVerb', wintypes.LPCWSTR), ('lpFile', wintypes.LPCWSTR), ('lpParameters', wintypes.LPCWSTR),
        ('lpDirectory', wintypes.LPCWSTR), ('nShow', ctypes.c_int), ('hInstApp', wintypes.HINSTANCE),
        ('lpIDList', ctypes.c_void_p), ('lpClass', wintypes.LPCWSTR), ('hkeyClass', wintypes.HKEY),
        ('dwHotKey', wintypes.DWORD), ('hIcon', wintypes.HANDLE), ('hProcess', wintypes.HANDLE),
    ]


def request_runas(executable, arguments, root, owner_hwnd):
    execute = ctypes.WinDLL('shell32', use_last_error=True).ShellExecuteExW
    execute.argtypes = [ctypes.POINTER(_ShellExecuteInfo)]
    execute.restype = wintypes.BOOL
    info = _ShellExecuteInfo()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x100 | 0x400  # SEE_MASK_NOASYNC | SEE_MASK_FLAG_NO_UI (caller reports launch errors)
    info.hwnd, info.lpVerb = owner_hwnd, 'runas'
    info.lpFile = str(executable)
    info.lpParameters = subprocess.list2cmdline(arguments)
    info.lpDirectory, info.nShow = str(root), 1
    if execute(ctypes.byref(info)):
        return True
    error = ctypes.get_last_error()
    if error == 1223:  # ERROR_CANCELLED
        return False
    raise ctypes.WinError(error)


def launch_elevated_ui(root, owner_hwnd, config_digest):
    executable, arguments = elevation_command(root, config_digest)
    return request_runas(executable, arguments, root, owner_hwnd)
