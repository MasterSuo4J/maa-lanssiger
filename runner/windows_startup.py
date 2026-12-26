"""Prepare the Windows client before a queue or a startup-only check."""
import time

from maa.pipeline import JOCR

from shared.evidence import checkpoint
from shared.windows_client import Desktop, game_windows
from shared.windows_host import close_client, launch_client
from . import startup_pages
from .startup_pages import LABELS, READY, _anchor, _center


def identify(nav, image):
    return startup_pages.identify(nav, image, windows=True)


def _login_point(nav, image):
    # The label pulses. Both methods locate the text on this same checked frame.
    start = _anchor(nav, image, 'start', (565, 625, 162, 40), .82, 5)
    if start:
        return _center(start)
    params = JOCR(roi=(561, 616, 174, 51), expected=['^点击开始游戏$'], threshold=.9)
    detail = nav.wait(nav.tasker.post_recognition('OCR', params, image), 'WindowsLogin').get()
    rec = detail.nodes[0].recognition if detail and detail.nodes else None
    hits = rec.filtered_results if rec and rec.hit else []
    return _center(hits[0].box) if len(hits) == 1 else None


class WindowsStartup:
    def __init__(self, nav, emit, report, cold_check):
        self.nav, self.emit, self.report = nav, emit, report
        self.cold_check = cold_check
        self.process = self.identity = None

    def status(self, message):
        self.emit('windows_status', message=message)

    def prepare_host(self):
        self.started = time.monotonic()
        matches = game_windows(Desktop())
        if matches:
            if self.cold_check:
                raise RuntimeError('游戏已经打开，未开始冷启动检查。')
            if len(matches) != 1:
                raise RuntimeError('发现多个梦幻模拟战窗口，请只保留本次使用的游戏窗口。')
            self.identity = matches[0]
            return
        self.status('正在以普通权限启动 Windows 游戏客户端')
        self.process, self.identity = launch_client(self.nav)
        self.report.update(launched=True, pid=self.process.pid,
                           window_seconds=round(time.monotonic() - self.started, 3))

    def verify_window(self, window):
        if window.identity != self.identity or (self.process and self.process.poll() is not None):
            raise RuntimeError('Windows 游戏窗口已更换，取消连接。')

    def enter(self):
        nav = self.nav
        self.status('正在识别 Windows 登录状态与游戏弹窗')
        previous = None
        since = time.monotonic()
        deadline = since + 150
        while time.monotonic() < deadline:
            nav.check_stop()
            current = identify(nav, nav.capture('windows-startup'))
            if current != previous:
                previous, since = current, time.monotonic()
                nav.record('windows_startup_page', page=current[0] if current else 'unknown')
            elif current:
                state, point = current
                dwell = 1.0 if state in READY else .2
                if time.monotonic() - since >= dwell and state not in self.report['actions']:
                    nav.game_window.verify_input(check_stop=nav.check_stop)
                    fresh = nav.capture('windows-recheck')
                    if identify(nav, fresh) != current:
                        previous = None
                        continue
                    if state in READY:
                        self.report.update(page=state, ready_seconds=round(time.monotonic() - self.started, 3))
                        checkpoint(nav, 'windows_ready', full=self.cold_check)
                        nav.record('windows_ready', **self.report)
                        self.status('已确认 Windows 游戏页面')
                        return state
                    if state == 'login':
                        point = _login_point(nav, fresh)
                    if point is not None:
                        self.status(LABELS[state])
                        checkpoint(nav, 'windows_before_' + state)
                        nav.record('windows_startup_action', page=state, point=point)
                        nav.wait(nav.controller.post_click(*point), 'windows_' + state)
                        self.report['actions'].append(state)
                        previous = None
            time.sleep(.12 if current else .32)
        raise TimeoutError('未确认 Windows 游戏页面。请检查登录、协议、更新或弹窗，未启动日常任务。')

    def finish_check(self):
        if not self.cold_check or not self.process or self.report.get('page') != 'home':
            raise RuntimeError('未确认本轮冷启动到达浮空城，取消自动关闭。')
        self._close('home')

    def finish_queue(self):
        if self.cold_check or not self.process:
            raise RuntimeError('仅可关闭本次队列启动的 Windows 游戏。')
        self._close(self.nav.stable_state())

    def _close(self, page):
        nav = self.nav
        self.verify_window(nav.game_window)
        nav.game_window.verify_input(check_stop=nav.check_stop)
        if page not in READY or identify(nav, nav.capture('windows-before-close')) != (page, None):
            raise RuntimeError('关闭前页面已变化，未发送关闭请求。')
        self.status('正在正常退出本轮启动的 Windows 游戏')
        started = time.monotonic()
        close_client(nav, self.identity, lambda: self.process.poll() is not None)
        self.report.update(closed=True, exit_code=self.process.returncode,
                           close_seconds=round(time.monotonic() - started, 3))
        self.status('已确认 Windows 游戏退出')
