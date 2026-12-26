"""Leased Maa lifecycle actions for the ordinary Windows client."""
import ctypes
from ctypes import wintypes
import os
import subprocess
import time

from maa.controller import CustomController

from runner.clients import WINDOWS_DEVICE_ID
from .windows_client import Desktop, game_windows
from .windows_path import resolve_client


class _AppController(CustomController):
    """Maa 5.12 Win32 has no start/stop implementation. No game input here."""
    def __init__(self, nav):
        self.nav = nav
        self.lease = nav.lease
        self.desktop = Desktop()
        self.process = self.expected = self.error = None
        super().__init__()

    def request_uuid(self):
        return WINDOWS_DEVICE_ID

    def connect(self):
        return (self.lease is self.nav.lease and getattr(self.lease, 'locked', False)
                and self.nav.config['address'] == WINDOWS_DEVICE_ID)

    def _dispatch(self, intent, action):
        try:
            if intent != WINDOWS_DEVICE_ID or not self.connect():
                raise RuntimeError('Windows 游戏目标或设备锁已变更。')
            self.nav.startup_dispatch(action)
            return True
        except (Exception, KeyboardInterrupt) as error:
            self.error = error
            return False

    def start_app(self, intent):
        return self._dispatch(intent, self._launch)

    def _launch(self):
        if self.desktop.process(os.getpid())[1]:
            raise RuntimeError('请以普通权限打开助手，再自动启动 Windows 游戏。')
        self.client = resolve_client(self.nav.config)
        if self.process is not None or game_windows(self.desktop):
            raise RuntimeError('游戏已启动，未重复打开。')
        self.process = subprocess.Popen(
            [str(self.client)], cwd=self.client.parent, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)

    def stop_app(self, intent):
        return self._dispatch(intent, self._close)

    def _close(self):
        if not self.expected or game_windows(self.desktop) != [self.expected]:
            raise RuntimeError('游戏窗口已更换，取消关闭。')
        post = self.desktop.user.PostMessageW
        post.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        post.restype = wintypes.BOOL
        self.desktop.checked(post(self.expected.hwnd, 0x0010, 0, 0))  # WM_CLOSE, never force quit

    def run(self, action):
        self.nav.check_stop()
        if not self.post_connection().wait().succeeded:
            raise RuntimeError('无法确认 Windows 游戏设备锁。')
        job = self.nav.startup_dispatch(action, WINDOWS_DEVICE_ID)
        job.wait()  # Complete the short callback before releasing the lease, even on Stop.
        if self.error:
            raise self.error
        if not job.succeeded:
            raise RuntimeError('MaaFramework 未完成 Windows 客户端操作。')

    def unsupported(self, *args):
        return False

    screencap = click = swipe = touch_down = touch_move = touch_up = unsupported
    click_key = input_text = key_down = key_up = unsupported


def launch_client(nav):
    host = _AppController(nav)
    host.run(host.post_start_app)
    process = host.process
    nav.record('windows_launch', pid=process.pid)
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        nav.check_stop()
        if process.poll() is not None:
            raise RuntimeError(f'Windows 客户端在显示窗口前退出，退出码 {process.returncode}。')
        matches = game_windows(host.desktop)
        if matches:
            game = matches[0]
            if len(matches) != 1 or game.pid != process.pid or game.image != host.client or game.elevated:
                raise RuntimeError('启动后的游戏进程与所选普通权限客户端不一致。')
            if min(host.desktop.size(game.hwnd, client=True)) > 0:
                return process, game
        time.sleep(.12)
    raise TimeoutError('等待 Windows 游戏窗口超时。')


def close_client(nav, expected, exited):
    """For a requested startup check only. Require both process and window exit."""
    nav.check_stop()
    if nav.game_window.identity != expected or exited():
        raise RuntimeError('原 Windows 游戏进程已改变，取消关闭。')
    host = _AppController(nav)
    host.expected = expected
    host.run(host.post_stop_app)
    nav.record('windows_close_requested', pid=expected.pid)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        nav.check_stop()
        if exited() and not game_windows(host.desktop):
            nav.record('windows_exited', pid=expected.pid)
            return
        time.sleep(.1)
    raise TimeoutError('未确认 Windows 游戏正常退出，未强制结束进程。')
