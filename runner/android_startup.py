"""Prepare the selected Android client before any daily task is dispatched."""
import re
import time

import numpy as np
from maa.pipeline import JTemplateMatch

from framework_runtime import enable_framework_shell
from shared.evidence import checkpoint
from shared.ld_host import LDHost

PACKAGE = 'com.zlongame.mhmnz'
READY = {'home': 'HomeHeroes', 'world': 'WorldFloatingCity', 'secret': 'SecretTitle'}
LABELS = {'announcement': '关闭游戏公告', 'login': '进入当前区服', 'gain': '收起签到奖励',
          'sign': '关闭签到页', 'activity': '关闭活动页'}


def launcher_component(text):
    # Pass only a unique launcher of the selected game to post_start_app.
    # Package-only launch uses monkey, which failed on LDPlayer 14.
    matches = [s.strip() for s in text.splitlines()
               if re.fullmatch(re.escape(PACKAGE) + r'/[.\w$]+', s.strip(), flags=re.ASCII)]
    if len(matches) != 1:
        raise RuntimeError('未找到唯一的梦幻模拟战启动入口，请检查安装和登录状态。')
    return matches[0]


def _match(nav, image, name, templates, roi, threshold, method=10001):
    # Inverted normalized squared difference also rejects a dimmed background.
    params = JTemplateMatch(template=templates, roi=tuple(roi), method=method,
                            threshold=[threshold] * len(templates))
    detail = nav.wait(nav.tasker.post_recognition('TemplateMatch', params, image), name).get()
    rec = detail.nodes[0].recognition if detail and detail.nodes else None
    if rec is None:
        raise RuntimeError('启动页面识别不可用 · ' + name)
    hits = list(rec.filtered_results) if rec.hit else []
    if len(hits) > 1:
        raise RuntimeError('启动页面定位不唯一 · ' + name)
    return tuple(hits[0].box) if hits else None


def _anchor(nav, image, name, roi, threshold=.96, method=10001):
    return _match(nav, image, 'Android_' + name, [f'android_startup/{name}.png'], roi,
                  threshold, method)


def _center(box):
    x, y, w, h = box
    return (x + w // 2, y + h // 2)


def initial_loading(nav, image):
    """Only the sampled publisher splash and game loading screen."""
    if (_anchor(nav, image, 'zero', (584, 639, 112, 45), .985)
            and _anchor(nav, image, 'empty_bar', (276, 649, 120, 33), .985)
            and _anchor(nav, image, 'logo', (646, 161, 170, 106), .985)):
        return 'zero'
    if (_anchor(nav, image, 'loading_bar', (277, 649, 38, 34), .985)
            and _anchor(nav, image, 'logo', (646, 161, 170, 106), .985)):
        return 'loading'
    if (_anchor(nav, image, 'splash_left', (170, 262, 245, 84), .985)
            and _anchor(nav, image, 'splash_right', (858, 271, 273, 77), .985)):
        return 'splash'
    return None


def game_not_responding(nav, image):
    return bool(_anchor(nav, image, 'anr_title', (295, 241, 380, 69), .98)
                and _anchor(nav, image, 'anr_wait', (296, 443, 199, 65), .98))


def identify(nav, image):
    """One screen, including foreground ownership of every possible click."""
    def hit(name, roi, *args):
        return _anchor(nav, image, name, roi, *args)

    notice = hit('notice', (747, 43, 153, 56))
    activity = hit('activity', (557, 41, 166, 64))
    if notice or activity:
        if notice and activity:
            return None
        close = hit('close' if notice else 'activity_close', (1120, 39, 74, 78))
        return (('announcement' if notice else 'activity'), _center(close)) if close else None

    # Do not dismiss a generic reward or a live purchase dialog. This is the
    # automatic login reward over the dimmed daily sign-in panel specifically.
    if hit('gain', (490, 149, 300, 103)):
        if hit('dim_sign', (65, 666, 127, 48)) and hit('gain_edge', (868, 422, 108, 92)):
            return 'gain', (1021, 511)  # verified blank area outside the card
        return None
    if hit('sign', (65, 666, 127, 48)):
        close = hit('sign_close', (1190, 10, 77, 80))
        if close and hit('review', (1117, 484, 133, 57)):
            return 'sign', _center(close)
        return None

    if hit('select', (710, 574, 124, 42)):
        # The account loading overlay hides the scan button. Do not change
        # servers, switch accounts or tick the agreement on the user's behalf.
        if hit('scan', (1209, 137, 57, 57)) and hit('checked', (489, 668, 28, 28)):
            # The text pulses independently of these stable page anchors.
            # Check its actual position only on the final pre-click frame.
            return 'login', None
        return None

    state = nav.recognize(image)
    if state in READY:
        key = READY[state]
        node = nav.pipeline[key]
        templates = node['template']
        if _match(nav, image, key + '_foreground',
                  [templates] if isinstance(templates, str) else templates, node['roi'], .89):
            return state, None
    from .android_return import identify_return
    route = identify_return(nav, image)
    return (route, None) if route else None


class AndroidStartup:
    def __init__(self, nav, emit, report):
        self.nav, self.emit, self.report = nav, emit, report
        self.host = LDHost(nav)

    def status(self, message):
        self.emit('android_status', message=message)

    def prepare_host(self):
        self.started = time.monotonic()
        self.status('正在检查并启动所选雷电实例')
        return self.host.prepare()

    def connect(self):
        nav = self.nav
        self.status('等待安卓连接就绪')
        started = time.monotonic()
        deadline = started + 45
        prior_retries = self.report.setdefault('connection_retries', 0)
        while True:
            job = nav.startup_dispatch(nav.controller.post_connection)
            try:
                nav.wait(job, 'connect')
                break
            except RuntimeError:
                # Retrying connection is safe only after the prior job ends.
                if not job.done or time.monotonic() >= deadline:
                    raise
                self.report['connection_retries'] += 1
                if self.report['connection_retries'] == prior_retries + 1:
                    self.status('安卓连接尚未就绪，正在重试')
                time.sleep(.5)
        enable_framework_shell()
        while self.shell('getprop sys.boot_completed') != '1':
            nav.check_stop()
            if time.monotonic() >= deadline:
                raise TimeoutError('等待安卓系统启动超时。')
            time.sleep(.5)
        seconds = round(time.monotonic() - started, 3)
        self.report['connect_seconds'] = round(self.report.get('connect_seconds', 0) + seconds, 3)
        nav.record('android_connected', retries=self.report['connection_retries'] - prior_retries,
                   seconds=seconds)

    def shell(self, command):
        nav = self.nav
        job = nav.startup_dispatch(nav.controller.post_shell, command, timeout=10000)
        return nav.wait(job, 'android_query').get().strip()

    def foreground(self, package=PACKAGE):
        focus = [s.strip() for s in self.shell('dumpsys window displays').splitlines()
                 if s.strip().startswith('mCurrentFocus=')]
        return len(focus) == 1 and ' ' + package + '/' in focus[0]

    def launch_game(self):
        if not self.foreground():
            component = launcher_component(self.shell(
                'cmd package resolve-activity --brief -a android.intent.action.MAIN '
                '-c android.intent.category.LAUNCHER ' + PACKAGE))
            self.status('正在启动梦幻模拟战')
            if not self.foreground():
                self.nav.wait(self.nav.controller.post_start_app(component), 'start_game')
                self.report['actions'].append('launch_game')
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            self.nav.check_stop()
            if self.foreground():
                image, _ = self.nav._adb_frame()
                if image.shape[:2] == (720, 1280):
                    return
            time.sleep(.4)
        raise TimeoutError('等待梦幻模拟战进入横屏超时，请检查游戏和登录状态。')

    def prepare_game(self):
        nav = self.nav
        nav.verify_android_display()
        # LD14 can report sys.boot_completed while the launcher is still
        # initializing. Immediate game starts stalled or triggered an ANR
        # in cold-boot trials. Never delay an already open instance or game.
        if self.host.owns_current() and not self.foreground():
            self.status('雷电刚开机，正在等待安卓初始化')
            until = time.monotonic() + 12
            while time.monotonic() < until:
                nav.check_stop()
                time.sleep(.2)
            if not self.host.owns_current():
                raise RuntimeError('雷电实例已更换，未启动游戏。')
        self.launch_game()
        self.status('正在识别登录状态与游戏弹窗')

    def enter(self):
        nav = self.nav
        self.prepare_game()
        state = self.reach_ready()
        nav.verify_environment()
        nav.enable_ld_capture()
        self.report.update(ready=state, startup_seconds=round(time.monotonic()-self.started, 3))
        nav.record('android_ready', **self.report)
        self.status('已确认游戏页面，准备执行任务')

    def record_stall(self, phase, seconds):
        # A restart erases Android's live service state. Collect only the
        # game's service labels and execution timers, never intents or extras.
        services = None
        if not self.nav.offline:
            try:
                services = self.shell(
                    f"dumpsys -t 1 activity services {PACKAGE} | "
                    "grep -E '^[[:space:]]*[*] ServiceRecord|executeNesting=|executingStart=' | head -60"
                ).splitlines()
            except RuntimeError:
                pass  # Optional evidence never authorizes a restart.
        self.nav.record('android_loading_stall', phase=phase,
                        seconds=round(seconds, 1), services=services)

    def recover_loading(self, phase, stalled, *, restart_host=False, elapsed=None):
        # Both recovery steps belong exclusively to this cold boot. No
        # recovery after a UI interaction, even if the loading screen returns.
        nav = self.nav
        expected = ['launch_game', 'restart_stalled_game', 'launch_game'] if restart_host else ['launch_game']
        if self.report['actions'] != expected or not self.host.owns_current():
            return False
        if phase not in ('zero', 'splash', 'loading'):
            return False
        if elapsed is not None:
            self.record_stall(phase, elapsed)
        if not self.foreground():
            return False
        fresh = nav.capture('loading-recheck')
        if not np.array_equal(stalled, fresh) or initial_loading(nav, fresh) != phase:
            return False
        checkpoint(nav, 'android_stalled_loading', full=True)
        if restart_host:
            self.status('游戏再次停在同一加载画面，正在重启本次启动的雷电实例')
            self.report['actions'].append('restart_stalled_host')
            nav.record('android_restart_stalled_host', phase=phase)
            if not self.host.owns_current() or not self.foreground() or not self.host.close_owned():
                raise RuntimeError('无法确认原雷电实例与游戏状态，已停止启动恢复。')
            # Keep the lease, controller and tasker. Reconnect only after
            # LDHost has verified the new player/VM and the same ADB path.
            nav.check_stop()
            if self.host.prepare() != nav.adb_path or not self.host.owns_current():
                raise RuntimeError('重启后未确认雷电实例归属或 ADB 路径。')
            self.connect()
            if not nav.tasker.inited or not self.host.owns_current():
                raise RuntimeError('重启后未确认雷电与 Maa 连接。')
            self.report['host_restarted'] = True
            self.prepare_game()
            return True
        self.status('游戏停在登录前的加载画面，正在重新启动游戏')
        self.report['actions'].append('restart_stalled_game')
        nav.record('android_restart_stalled_game', phase=phase)
        nav.wait(nav.controller.post_stop_app(PACKAGE), 'stop_stalled_game')
        until = time.monotonic() + 10
        while self.foreground():
            if time.monotonic() >= until:
                raise TimeoutError('未能确认游戏已退出，不重复重启。')
            time.sleep(.25)
        self.launch_game()
        return True

    def recover_crash(self):
        # Android dismissed its own ANR and returned to the launcher. No
        # system dialog input, no relaunch on a normal app switch.
        if self.report['actions'] != ['launch_game'] or not self.host.owns_current():
            return False
        if not self.foreground('com.android.launcher3'):
            return False
        if self.shell('pidof ' + PACKAGE + ' || echo stopped') != 'stopped':
            return False
        if not self.foreground('com.android.launcher3'):
            return False
        self.status('安卓已关闭未响应的游戏，正在重新启动')
        self.report['actions'].append('restart_after_anr')
        self.nav.record('android_restart_after_anr')
        self.launch_game()
        return True

    def reach_ready(self):
        nav = self.nav
        deadline = time.monotonic() + 150
        previous = pending = None
        loading = still = None
        first_stall = None
        loading_announced = False
        self.report['loading_recognition_skips'] = 0
        saw_anr = False
        since = time.monotonic()
        while time.monotonic() < deadline:
            nav.check_stop()
            image = nav.capture('android-startup', allow_portrait=True)
            if image.shape[:2] != (720, 1280):
                if saw_anr and self.recover_crash():
                    previous = loading = None
                    loading_announced = False
                    deadline = time.monotonic() + 150
                    continue
                raise RuntimeError('游戏已离开横屏，请检查安卓状态。未执行日常任务。')
            # Observe loading after a relaunch too, including a cold restart.
            launched = self.report['actions'][-1:] == ['launch_game']
            # EvidenceStore gives us immutable frames. Only a known pre-login
            # loading screen can skip recognition, never a clickable page.
            unchanged = launched and loading is not None and np.array_equal(still, image)
            phase = None
            if unchanged:
                phase = loading
                self.report['loading_recognition_skips'] += 1
            elif launched and game_not_responding(nav, image):
                previous = loading = None
                if not saw_anr:
                    self.status('安卓提示梦幻模拟战无响应，等待系统处理')
                    checkpoint(nav, 'android_game_not_responding')
                saw_anr = True
                time.sleep(.25)
                continue
            elif launched:
                phase = initial_loading(nav, image)
            saw_anr = False
            if phase:
                previous = None
                if loading != phase:
                    loading, still, since = phase, image, time.monotonic()
                    nav.record('android_loading', phase=phase)
                    if not loading_announced:
                        self.status('游戏加载中，正在等待登录页')
                        loading_announced = True
                elif not unchanged:
                    # Even a one-pixel change invalidates the stall timer.
                    still, since = image, time.monotonic()
                elif time.monotonic() - since >= 45:
                    repeated = first_stall is not None and np.array_equal(first_stall, still)
                    if self.report['actions'] == ['launch_game'] or repeated:
                        if self.recover_loading(phase, still, restart_host=repeated,
                                                elapsed=time.monotonic() - since):
                            first_stall = None if repeated else still
                            loading_announced = False
                            deadline = time.monotonic() + 150
                        loading = still = None
                time.sleep(.5)
                continue
            loading = still = None
            current = identify(nav, image)
            if current != previous:
                previous, since = current, time.monotonic()
                nav.record('android_startup_page', page=current[0] if current else 'unknown')
            elif current is not None and current != pending:
                state, point = current
                # Let stacked login overlays settle before accepting the main UI.
                dwell = 1.0 if state in READY else .2
                if time.monotonic() - since >= dwell and self.foreground():
                    fresh = nav.capture('android-recheck')
                    if identify(nav, fresh) != current:
                        previous = None
                        continue
                    nav.check_stop()
                    if state in READY:
                        return state
                    if state == 'login':
                        start = _anchor(nav, fresh, 'start', (565, 625, 162, 40), .82, 5)
                        if not start:
                            time.sleep(.1)
                            continue
                        point = _center(start)
                    self.status(LABELS.get(state, '正在退出已识别的子页面'))
                    checkpoint(nav, 'android_before_' + state)
                    nav.record('android_startup_action', page=state, point=point)
                    if state.startswith('return:'):
                        from .android_return import dispatch_return
                        dispatch_return(nav, fresh, state)
                    elif point is not None:
                        nav.wait(nav.controller.post_click(*point), 'android_' + state)
                    else:
                        raise RuntimeError('无法定位启动操作 · ' + state)
                    self.report['actions'].append(state)
                    pending, previous = current, None
            time.sleep(.2 if current else .45)
        if loading and time.monotonic() - since >= 45:
            self.report['stalled_phase'] = loading
            self.report['stalled_seconds'] = round(time.monotonic() - since, 1)
            prefix = '游戏重启后仍' if self.report['actions'].count('launch_game') > 1 else '游戏'
            raise TimeoutError(f"{prefix}停在登录前的加载画面，连续{self.report['stalled_seconds']}秒未变化，未启动日常任务。")
        raise TimeoutError('无法确认可执行页面。请检查登录、更新或未识别的弹窗，未启动日常任务。')

    def finish(self):
        started = time.monotonic()
        self.report['closed'] = self.host.close_owned()
        if self.report['closed']:
            self.report['close_seconds'] = round(time.monotonic() - started, 3)
            self.status('已关闭本次启动的雷电实例')
