"""Bind Maa to one freshly discovered Langrisser game window.

Windows is used only for process identity, integrity and host window geometry.
FramePool captures the client and Maa maps its 1280×720 actions to native pixels.
"""
import ctypes
from ctypes import wintypes
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
import json
import os
import time

import numpy as np
from maa.controller import CustomController, Win32Controller
from maa.define import MaaWin32InputMethodEnum, MaaWin32ScreencapMethodEnum
from maa.toolkit import Toolkit

from framework_runtime import DeviceLease, EnvironmentMismatch
from runner.clients import WINDOWS_DEVICE_ID


TITLE = '梦幻模拟战'
WINDOW_CLASS = 'UnityWndClass'
EXECUTABLE = 'langrisser.exe'


def windows_lease():
    # Source and installed copies share one lock for the same physical client.
    return DeviceLease(Path(os.environ['LOCALAPPDATA']) / 'LangrisserAssistant' / 'locks', WINDOWS_DEVICE_ID)


def cpu_inference_requested(maa_version):
    override = os.environ.get('LANGRISSER_PC_OCR')
    if override:
        return override.lower() == 'cpu'
    local = os.environ.get('LOCALAPPDATA')
    computer = os.environ.get('COMPUTERNAME')
    if not local or not computer:
        return False
    try:
        path = Path(local) / 'LangrisserAssistant' / 'windows-inference.json'
        preference = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return False
    return (isinstance(preference, dict) and preference.get('provider') == 'cpu'
            and preference.get('computer') == computer and preference.get('maa_version') == maa_version)


@dataclass(frozen=True)
class Identity:
    hwnd: int
    pid: int
    image: Path
    elevated: bool


class MonitorInfo(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('monitor', wintypes.RECT),
                ('work', wintypes.RECT), ('flags', wintypes.DWORD)]


class Desktop:
    def __init__(self):
        self.user = ctypes.WinDLL('user32', use_last_error=True)
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        self.security = ctypes.WinDLL('advapi32', use_last_error=True)
        hwnd, handle, dword = wintypes.HWND, wintypes.HANDLE, wintypes.DWORD
        rect = ctypes.POINTER(wintypes.RECT)
        def bind(lib, name, result, *arguments):
            fn = getattr(lib, name)
            fn.restype = result
            fn.argtypes = arguments
        bind(self.user, 'GetWindowThreadProcessId', dword, hwnd, ctypes.POINTER(dword))
        bind(self.user, 'SetThreadDpiAwarenessContext', handle, handle)
        bind(self.user, 'GetClientRect', wintypes.BOOL, hwnd, rect)
        bind(self.user, 'GetWindowRect', wintypes.BOOL, hwnd, rect)
        bind(self.user, 'MonitorFromWindow', handle, hwnd, wintypes.DWORD)
        bind(self.user, 'GetMonitorInfoW', wintypes.BOOL, handle, ctypes.POINTER(MonitorInfo))
        bind(self.user, 'IsZoomed', wintypes.BOOL, hwnd)
        bind(self.user, 'IsIconic', wintypes.BOOL, hwnd)
        bind(self.user, 'SetForegroundWindow', wintypes.BOOL, hwnd)
        bind(self.user, 'GetForegroundWindow', hwnd)
        bind(self.user, 'WindowFromPoint', hwnd, wintypes.POINT)
        bind(self.user, 'ClientToScreen', wintypes.BOOL, hwnd, ctypes.POINTER(wintypes.POINT))
        bind(self.user, 'GetAncestor', hwnd, hwnd, wintypes.UINT)
        bind(self.user, 'SetWindowPos', wintypes.BOOL, hwnd, hwnd, ctypes.c_int,
             ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT)
        bind(self.kernel, 'OpenProcess', handle, dword, wintypes.BOOL, dword)
        bind(self.kernel, 'CloseHandle', wintypes.BOOL, handle)
        bind(self.kernel, 'QueryFullProcessImageNameW', wintypes.BOOL, handle, dword,
             wintypes.LPWSTR, ctypes.POINTER(dword))
        bind(self.security, 'OpenProcessToken', wintypes.BOOL, handle, dword, ctypes.POINTER(handle))
        bind(self.security, 'GetTokenInformation', wintypes.BOOL, handle, ctypes.c_int,
             ctypes.c_void_p, dword, ctypes.POINTER(dword))

    @staticmethod
    def checked(value):
        if not value:
            raise ctypes.WinError(ctypes.get_last_error())
        return value

    @contextmanager
    def physical_pixels(self):
        previous = self.checked(self.user.SetThreadDpiAwarenessContext(-4))
        try:
            yield
        finally:
            self.user.SetThreadDpiAwarenessContext(previous)

    def pid(self, hwnd):
        value = wintypes.DWORD()
        self.checked(self.user.GetWindowThreadProcessId(hwnd, ctypes.byref(value)))
        return value.value

    def process(self, pid):
        proc = self.checked(self.kernel.OpenProcess(0x1000, False, pid))  # QUERY_LIMITED_INFORMATION
        try:
            buf = ctypes.create_unicode_buffer(32768)
            n = wintypes.DWORD(len(buf))
            self.checked(self.kernel.QueryFullProcessImageNameW(proc, 0, buf, ctypes.byref(n)))
            token = wintypes.HANDLE()
            self.checked(self.security.OpenProcessToken(proc, 8, ctypes.byref(token)))  # TOKEN_QUERY
            try:
                elevated = wintypes.DWORD()
                self.checked(self.security.GetTokenInformation(token, 20, ctypes.byref(elevated),
                             ctypes.sizeof(elevated), ctypes.byref(n)))  # TokenElevation
                return Path(buf.value), bool(elevated.value)
            finally:
                self.kernel.CloseHandle(token)
        finally:
            self.kernel.CloseHandle(proc)

    def size(self, hwnd, *, client):
        rect = wintypes.RECT()
        with self.physical_pixels():
            query = self.user.GetClientRect if client else self.user.GetWindowRect
            self.checked(query(hwnd, ctypes.byref(rect)))
        return rect.right - rect.left, rect.bottom - rect.top

    def placement(self, hwnd):
        rect = wintypes.RECT()
        with self.physical_pixels():
            self.checked(self.user.GetWindowRect(hwnd, ctypes.byref(rect)))
        return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top

    def work_area(self, hwnd):
        with self.physical_pixels():
            monitor = self.checked(self.user.MonitorFromWindow(hwnd, 2))  # nearest monitor
            info = MonitorInfo()
            info.size = ctypes.sizeof(info)
            self.checked(self.user.GetMonitorInfoW(monitor, ctypes.byref(info)))
        return info.work.left, info.work.top, info.work.right, info.work.bottom

    def place(self, hwnd, bounds):
        with self.physical_pixels():
            # NOZORDER | NOACTIVATE | NOOWNERZORDER
            self.checked(self.user.SetWindowPos(hwnd, None, *bounds, 0x0214))

    def check_exposure(self, hwnd, points, size):
        with self.physical_pixels():
            origin = wintypes.POINT()
            self.checked(self.user.ClientToScreen(hwnd, ctypes.byref(origin)))
            for x, y in points:
                if not (0 <= x < size[0] and 0 <= y < size[1]):
                    raise EnvironmentMismatch('游戏操作位置超出 Windows 客户区。')
                point = wintypes.POINT(origin.x + x, origin.y + y)
                top = self.user.WindowFromPoint(point)
                if not top or self.user.GetAncestor(top, 2) != hwnd:  # GA_ROOT
                    raise EnvironmentMismatch('游戏操作位置被其他窗口遮挡，已取消本次输入。')


def game_windows(desktop):
    matches = []
    for w in Toolkit.find_desktop_windows():
        if (w.window_name, w.class_name) != (TITLE, WINDOW_CLASS):
            continue
        pid = desktop.pid(w.hwnd)
        try:
            image, elevated = desktop.process(pid)
        except PermissionError as error:
            raise EnvironmentMismatch(
                'Windows 拒绝读取游戏进程权限。请用普通权限打开 Client\\Langrisser.exe，或以管理员身份运行助手。'
            ) from error
        if image.name.casefold() == EXECUTABLE:
            matches.append(Identity(w.hwnd, pid, image, elevated))
    return matches


def discover_windows():
    with closing(windows_lease()):
        matches = game_windows(Desktop())
    if len(matches) > 1:
        raise EnvironmentMismatch('发现多个梦幻模拟战游戏窗口，请只保留本次要运行的客户端。')
    return [dict(name=TITLE, device_id=WINDOWS_DEVICE_ID) for _ in matches]


def fit_client(size):
    w, h = size
    units = min(w // 16, h // 9)
    if units < 1:
        raise EnvironmentMismatch('Windows 游戏客户区不可见。请恢复游戏窗口。')
    return 16 * units, 9 * units


class GameWindow:
    def __init__(self, desktop=None):
        self.desktop = desktop or Desktop()
        matches = game_windows(self.desktop)
        if not matches:
            raise EnvironmentMismatch('未发现「梦幻模拟战」游戏窗口。请用普通权限打开 Client\\Langrisser.exe 并保持窗口可见。')
        if len(matches) != 1:
            raise EnvironmentMismatch(f'需要唯一的「梦幻模拟战」Langrisser.exe 窗口，当前发现 {len(matches)} 个。')
        self.identity = matches[0]
        self.first_input = True
        self.original_outer = self.adjusted_outer = None
        if self.identity.elevated and not self.desktop.process(os.getpid())[1]:
            raise EnvironmentMismatch('Windows 游戏以管理员权限运行。请以普通权限重开游戏，或以管理员身份运行助手。')

    def prepare(self):
        d, hw = self.desktop, self.identity.hwnd
        if d.user.IsIconic(hw):
            raise EnvironmentMismatch('请恢复已最小化的 Windows 游戏窗口。')
        size = d.size(hw, client=True)
        if d.user.IsZoomed(hw):
            target = fit_client(size)
            if size != target:
                raise EnvironmentMismatch('当前最大化客户区不是 16:9，请先还原为普通窗口。')
        else:
            left, top, right, bottom = d.work_area(hw)
            x, y, outer_w, outer_h = original = d.placement(hw)
            border_w, border_h = outer_w-size[0], outer_h-size[1]
            # Keep the full window on its original monitor. Prefer 1:1 raster
            # matching at 1280×720, then the largest fitting 16:9 rectangle.
            target = fit_client((min(1280, right-left-border_w), min(720, bottom-top-border_h)))
            w, h = target[0]+border_w, target[1]+border_h
            adjusted = max(left, min(x, right-w)), max(top, min(y, bottom-h)), w, h
            if adjusted != original:
                d.place(hw, adjusted)
                self.original_outer, self.adjusted_outer = original, adjusted
        self.target = target
        self.verify()
        return size

    def verify(self):
        d, hw = self.desktop, self.identity.hwnd
        if d.pid(hw) != self.identity.pid or d.user.IsIconic(hw):
            raise EnvironmentMismatch('所选 Windows 游戏窗口已关闭、更换或最小化。')
        if d.size(hw, client=True) != self.target:
            raise EnvironmentMismatch('Windows 游戏客户区尺寸已变化，请重新开始本次执行。')

    def activate_for_queue(self, check_stop, *, from_assistant=True):
        """Complete the one foreground handoff before recognizing a queue action."""
        d, hw = self.desktop, self.identity.hwnd
        self.first_input = False
        check_stop()
        self.verify()
        previous = d.user.GetForegroundWindow()
        if previous == hw:
            return 'already_foreground'
        if from_assistant and previous and d.pid(previous) != os.getpid():
            raise EnvironmentMismatch('当前前台已切换到其他程序。请回到助手点击开始。')
        # SetForegroundWindow can return while the game's UI thread is still
        # processing activation. Ask once and observe; never repeat an action.
        d.user.SetForegroundWindow(hw)
        deadline = time.monotonic() + 1.25
        while True:
            check_stop()
            foreground = d.user.GetForegroundWindow()
            if foreground == hw:
                self.verify()
                return 'activated'
            if foreground and foreground != previous:
                raise EnvironmentMismatch('游戏切换前台时其他窗口取得了焦点，已取消本次输入。')
            if time.monotonic() >= deadline:
                raise EnvironmentMismatch('游戏未能取得前台。请还原游戏窗口，回到助手后重新开始。')
            time.sleep(.015)

    def verify_input(self, points=(), check_stop=None):
        if self.first_input:
            # Direct module/CLI callers may start from a console window.
            self.activate_for_queue(check_stop or (lambda: None), from_assistant=False)
        else:
            self.verify()
            if self.desktop.user.GetForegroundWindow() != self.identity.hwnd:
                raise EnvironmentMismatch('游戏已离开前台，已取消本次输入。')
        self.desktop.check_exposure(self.identity.hwnd, points, self.target)

    def close(self):
        if self.adjusted_outer is None:
            return
        d, hw = self.desktop, self.identity.hwnd
        try:
            if (d.pid(hw) == self.identity.pid and not d.user.IsZoomed(hw) and not d.user.IsIconic(hw)
                    and d.placement(hw) == self.adjusted_outer):
                d.place(hw, self.original_outer)
        except OSError:
            pass  # Closed/replaced windows must never be moved on teardown.
        finally:
            self.adjusted_outer = None


class GameController(CustomController):
    """Maa's pipeline and direct posts both pass through the same guarded callbacks."""
    def __init__(self, window, wait, check_stop):
        self.window = window
        self.wait_native, self.check_stop = wait, check_stop
        self.failure = None
        self.native = Win32Controller(window.identity.hwnd, MaaWin32ScreencapMethodEnum.FramePool,
                                      MaaWin32InputMethodEnum.Seize, MaaWin32InputMethodEnum.Seize)
        if not self.native.set_screenshot_use_raw_size(True):
            raise EnvironmentMismatch('MaaFramework 无法采集原始 Windows 客户区。')
        super().__init__()
        if not self.set_screenshot_target_short_side(720):
            raise EnvironmentMismatch('MaaFramework 无法设置 Windows 客户区缩放。')

    def request_uuid(self):
        return WINDOWS_DEVICE_ID

    def get_features(self):
        return 0  # Maa calls click/swipe with physical client pixels after resizing.

    def take_failure(self):
        reason, self.failure = self.failure, None
        return reason

    def connect(self):
        try:
            self.wait_native(self.native.post_connection(), 'Windows Maa 连接')
            return True
        except (Exception, KeyboardInterrupt) as error:
            self.failure = str(error)
            return False

    def release_input(self):
        # A stop can cancel the outer wait during an already posted drag. The
        # inner controller serializes inactive behind it, restores the pointer
        # mode and clears any native topmost/input state before releasing lease.
        if self.native.connected:
            self.native.post_inactive().wait()

    def screencap(self):
        try:
            self.window.verify()
            self.wait_native(self.native.post_screencap(), 'Windows Maa 客户区截图')
            image = self.native.cached_image
            if image.shape[:2][::-1] != self.window.target:
                raise EnvironmentMismatch('MaaFramework 原始截图尺寸与 Windows 游戏客户区不同。')
            return image
        except (Exception, KeyboardInterrupt) as error:
            self.failure = str(error)
            return np.empty((0, 0, 3), dtype=np.uint8)

    def _input(self, method, args, points=()):
        try:
            self.check_stop()
            self.window.verify_input(points, self.check_stop)
            self.check_stop()
            self.wait_native(method(*args), 'Windows Maa 游戏输入')
            return True
        except (Exception, KeyboardInterrupt) as error:
            self.failure = str(error)
            return False

    def click(self, x, y):
        return self._input(self.native.post_click, (x, y), [(x, y)])

    def swipe(self, x1, y1, x2, y2, duration):
        steps = max(abs(x2-x1), abs(y2-y1), 1)
        points = ((round(x1+(x2-x1)*i/steps), round(y1+(y2-y1)*i/steps)) for i in range(steps+1))
        return self._input(self.native.post_swipe, (x1, y1, x2, y2, duration), points)

    def click_key(self, key):
        return self._input(self.native.post_click_key, (key,))

    def post_press_key(self, key):
        # Existing shared modules use Android BACK for verified popup returns.
        return self.post_click_key(0x1B if key == 4 else key)

    def unsupported(self, *args):
        return False

    touch_down = touch_move = touch_up = key_down = key_up = input_text = unsupported
    start_app = stop_app = unsupported
