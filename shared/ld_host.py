"""LDPlayer 14 lifecycle. Android I/O stays on the leased Maa controller."""
from pathlib import Path
import re
import subprocess
import time
from typing import NamedTuple

from maa.toolkit import Toolkit


def _installs():
    import winreg
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, r'Software\leidian\LDPlayer14', 0, winreg.KEY_READ | view) as key:
                    yield Path(winreg.QueryValueEx(key, 'InstallDir')[0])
            except OSError:
                continue


def _directory(adb):
    if adb:
        path = Path(adb)
        if path.name.lower() != 'adb.exe':
            return None
        candidates = [path.parent]
    else:
        candidates = _installs()
    roots = {p.resolve() for p in candidates if p.is_absolute()
             and (p/'ldconsole.exe').is_file() and (p/'adb.exe').is_file()}
    if len(roots) > 1:
        raise RuntimeError('发现多个雷电 14 安装目录，请在连接设置中选择 adb.exe。')
    return next(iter(roots), None)


class _Instance(NamedTuple):
    window: int
    child: int
    state: int
    pid: int
    vm_pid: int

    @property
    def off(self):
        return self == (0, 0, 0, -1, -1)


class LDHost:
    def __init__(self, nav):
        self.nav = nav
        self._owned = None

    def _guard(self):
        self.nav.check_stop()
        if (self.lease is not self.nav.lease or not getattr(self.lease, 'locked', False)
                or self.address != self.nav.config['address']):
            raise RuntimeError('雷电设备锁已失效或目标地址已更改。')

    def _command(self, action):
        self._guard()
        cmd = [str(self.root/'ldconsole.exe'), action]
        if action != 'list2':
            cmd.extend(['--index', str(self.index)])
        # Only spawning is serialized with Stop. Never wait under the UI lock.
        proc = self.nav.startup_dispatch(lambda: subprocess.Popen(
            cmd, cwd=self.root, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdout=subprocess.PIPE if action == 'list2' else subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW))
        try:
            data, _ = proc.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()  # The console command only, never a player or VM.
            proc.communicate()
            raise TimeoutError(f'雷电 {action} 超时，操作结果未知。') from None
        self._guard()
        if proc.returncode:
            raise RuntimeError(f'雷电 {action} 失败，退出码 {proc.returncode}。')
        return data

    def _instance(self, *, optional=False):
        # LD14 list2: index, title, HWND, child HWND, state, player PID,
        # VM PID, width, height, DPI. Never need to decode localized titles.
        rows = [line.split(b',') for line in self._command('list2').splitlines() if line.strip()]
        matches = [r for r in rows if r[0] == str(self.index).encode()]
        if optional and not matches and rows and all(len(r) == 10 and r[0].isdigit() for r in rows):
            return None  # A custom emulator serial outside this installation.
        if len(matches) != 1 or len(matches[0]) != 10:
            raise RuntimeError(f'无法唯一确定雷电实例 {self.index}。')
        return _Instance(*map(int, matches[0][2:7]))

    def _device(self):
        self._guard()
        devices = [d for d in Toolkit.find_adb_devices() if d.address == self.address]
        self._guard()
        if len(devices) > 1:
            raise RuntimeError(f'多个设备占用 {self.address}。')
        return devices[0] if devices else None

    def _matches(self, row):
        device = self._device()
        if not device:
            return False
        if Path(device.adb_path).resolve() != self.root/'adb.exe':
            raise RuntimeError('雷电与 Maa 的 ADB 目录不一致。')
        ld = device.config.get('extras', {}).get('ld', {})
        if ld.get('enable') is not True:
            return False
        if (ld.get('index') != self.index or ld.get('pid') != row.vm_pid
                or not ld.get('path') or Path(ld['path']).resolve() != self.root):
            raise RuntimeError('雷电与 Maa 的实例或进程不一致。')
        return True

    def prepare(self):
        """Return the verified ADB path, or None for normal device discovery."""
        self.lease, self.address = self.nav.lease, self.nav.config['address']
        match = re.fullmatch(r'emulator-([1-9][0-9]{3,4})', self.address)
        if not match or not 5554 <= int(match[1]) <= 65534 or int(match[1]) % 2:
            return None
        self.index = (int(match[1]) - 5554) // 2
        self._guard()
        self.root = _directory(self.nav.config.get('adb_path'))
        if self.root is None:
            return None
        row = self._instance(optional=True)
        if row is None:
            return None
        if row.off:
            if self._device():
                raise RuntimeError(f'雷电尚未启动，{self.address} 已被其他设备占用。')
            row = self._instance()  # The user might have started it during discovery.
        launched = row.off
        if launched:
            self._command('launch')
            self.nav.record('ld_launch', index=self.index)
        deadline = time.monotonic() + 90
        pid = vm_pid = None
        while time.monotonic() < deadline:
            if (pid and row.pid != pid) or (vm_pid and row.vm_pid != vm_pid):
                raise RuntimeError('雷电进程在启动期间已更换或退出。')
            if row.pid > 0:
                pid = row.pid
            if row.vm_pid > 0:
                vm_pid = row.vm_pid
            # State 2 already advertises ADB while the guest is still starting.
            if row.state == 1 and pid and vm_pid and self._matches(row):
                if self._instance() != row:
                    raise RuntimeError('雷电实例在设备确认期间发生变化。')
                if launched:
                    self._owned = row
                self.nav.record('ld_ready', index=self.index, pid=pid, vm_pid=vm_pid, launched=launched)
                return str(self.root/'adb.exe')
            time.sleep(.5)
            row = self._instance()
        raise TimeoutError(f'等待雷电实例 {self.index} 与 Maa 设备就绪超时。')

    def owns_current(self):
        # Only a pre-existing or unmanaged instance may follow the warm path.
        # Losing a cold boot must not silently redirect input to its replacement.
        if self._owned is None:
            return False
        if self._instance() != self._owned or not self._matches(self._owned):
            raise RuntimeError('雷电实例已更换或 Maa 设备映射失效，已停止操作。')
        return True

    def close_owned(self):
        """Close only the exact instance launched and verified in this session."""
        if not self._owned:
            return False
        owned, self._owned = self._owned, None
        row = self._instance()
        if row.off:
            return False
        if row != owned:
            raise RuntimeError('雷电实例已改变，未发送关闭命令。')
        self._command('quit')
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            row = self._instance()
            if row.off:
                self.nav.record('ld_closed', index=self.index, pid=owned.pid, vm_pid=owned.vm_pid)
                return True
            if (row.pid > 0 and row.pid != owned.pid) or (row.vm_pid > 0 and row.vm_pid != owned.vm_pid):
                raise RuntimeError('雷电实例已被替换，未能确认退出。')
            time.sleep(.5)
        raise TimeoutError('等待雷电退出超时，未再次发送关闭命令。')
