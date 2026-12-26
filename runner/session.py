"""Exactly one Navigator owns the queue lease; old CLIs are never nested."""
from pathlib import Path
import threading
import time

from .storage import ROOT, read_config, read_json


class DispatchGate:
    """The stop flag and native post calls share a lock; no posts after stop."""
    def __init__(self, target, stopped, lock):
        self.target, self.stopped, self.lock = target, stopped, lock

    def __getattr__(self, name):
        value = getattr(self.target, name)
        if not name.startswith("post_") or name == "post_stop":
            return value

        def guarded(*args, **kwargs):
            with self.lock:
                if self.stopped.is_set():
                    raise KeyboardInterrupt("user_stopped")
                return value(*args, **kwargs)
        return guarded


class MaaSession:
    def __init__(self, device_id, output, stopped, emit):
        self.device_id, self.output = device_id, output
        self.stopped, self.emit = stopped, emit
        self.nav = None
        self.lock = threading.RLock()
        self.android_report = None
        self.windows_report = None
        self.cold_check = False
        self.queue_drained = False

    def enable_android_startup(self):
        self.android_report = dict(actions=[], closed=False)
        return self.android_report

    def enable_windows_startup(self, *, cold_check=False):
        self.windows_report = dict(actions=[], launched=False, closed=False)
        self.cold_check = cold_check
        return self.windows_report

    def __enter__(self):
        from navigation import Navigator
        owner = self

        class QueueNavigator(Navigator):
            def __init__(self, *args, **kwargs):
                if owner.android_report is not None:
                    from .android_startup import AndroidStartup
                    self.android_startup = AndroidStartup(self, owner.emit, owner.android_report)
                if owner.windows_report is not None:
                    from .windows_startup import WindowsStartup
                    self.windows_startup = WindowsStartup(self, owner.emit, owner.windows_report, owner.cold_check)
                try:
                    super().__init__(*args, **kwargs)
                    self.controller = DispatchGate(self.controller, owner.stopped, owner.lock)
                    self.tasker = DispatchGate(self.tasker, owner.stopped, owner.lock)
                except BaseException:
                    if not getattr(self, '_closed', False):
                        if hasattr(self, 'tasker'):
                            self.tasker.post_stop()
                        self.close()
                    raise

            def startup_dispatch(self, post, *args, **kwargs):
                with owner.lock:
                    self.check_stop()
                    return post(*args, **kwargs)

            def check_stop(self):
                super().check_stop()
                if owner.stopped.is_set() or getattr(self, "module_stopped", owner.stopped).is_set():
                    raise KeyboardInterrupt("user_stopped")
                if time.monotonic() >= getattr(self, "module_deadline", float("inf")):
                    raise RuntimeError("module_timeout")

            def record(self, event, **data):
                super().record(event, **data)
                if event in ("module_progress", "training_progress", "trial_progress", "daily_list_ready"):
                    owner.emit("progress", source=event, data=data)

        config = read_config()
        config["address"] = self.device_id
        # Lower-page modules already use this reviewed return-animation timeout.
        config["state_timeout_seconds"] = 25
        if self.device_id == 'windows:Langrisser':
            # Each poll captures a fresh FramePool image. Two independently
            # matched observations are still required by the module.
            config['poll_seconds'] = min(config['poll_seconds'], 0.12)
        self.nav = QueueNavigator(config, self.output)
        if self.stopped.is_set():
            self.request_stop()
            self.nav.close()
            raise KeyboardInterrupt("user_stopped")
        return self

    def set_output(self, output):
        output.mkdir(parents=True, exist_ok=False)
        if getattr(self.nav, 'evidence_store', None) is not None:
            self.nav.evidence_store.set_output(output)
        self.nav.output = output
        self.nav.module_deadline = float("inf")
        self.nav.module_stopped = self.stopped

    def prepare_queue_input(self):
        if self.android_report is not None:
            try:
                self.nav.android_startup.enter()
            except Exception as error:
                self.nav.save_failure(str(error))
                raise
            return
        window = self.nav.game_window
        if window is not None:
            start = time.monotonic()
            outcome = window.activate_for_queue(self.nav.check_stop)
            self.nav.record('windows_queue_foreground', outcome=outcome,
                            elapsed_ms=round((time.monotonic()-start)*1000, 2))
            if self.windows_report is not None:
                try:
                    self.nav.windows_startup.enter()
                except Exception as error:
                    self.nav.save_failure(str(error))
                    raise

    def finish_windows_queue(self):
        nav = self.nav
        nav.module_deadline = float('inf')
        nav.module_stopped = self.stopped
        nav.output = self.output
        try:
            nav.windows_startup.finish_queue()
        except Exception as error:
            self.windows_report['close_error'] = str(error)
            nav.save_failure(str(error))
            self.emit('windows_status', message=f'未能关闭 Windows 游戏 · {error}')

    def request_stop(self):
        with self.lock:
            self.stopped.set()
            if self.nav is not None:
                self.nav.stop()

    def _finish_current_summon(self, row_dir, recovery_dir, profile):
        """Resume only the failed raw receipt selected by this QueueWorker row."""
        from modules.daily_actions.resume import (
            SummonResumeUnavailable, can_finish_started_summon, finish_started_summon,
        )
        try:
            run = Path(self.output).resolve().parent
            row = Path(row_dir).resolve()
            if row.parent != run or recovery_dir.resolve() != row.with_name(row.name + '-recovery'):
                return None
            receipt = row / 'result.json'
            latest = read_json(run / 'progress.json')[-1]
            if latest['task_id'] != 'MOD-06' or Path(latest['raw_result']).resolve() != receipt:
                return None
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            return None
        if not can_finish_started_summon(receipt):
            return None
        try:
            continuation = finish_started_summon(self.nav, profile, receipt)
        except SummonResumeUnavailable:
            # No tail input was dispatched. Ordinary Back/main navigation
            # still applies if the game already closed the animation itself.
            return None
        if continuation.get('status') != 'completed' or continuation.get('final_state') not in ('home','world'):
            raise RuntimeError('summon_continuation_main_unverified')
        return continuation

    def recover_to_list(self, task_id, output):
        """Quiesce a failed module without clearing the user's stop request."""
        from .recovery import QueueRecovery
        job = self.nav.tasker.post_stop()
        deadline = time.monotonic()+5
        while not (job.done and not self.nav.tasker.running):
            if self.stopped.is_set():
                raise KeyboardInterrupt('user_stopped')
            if time.monotonic() >= deadline:
                raise RuntimeError('queue_recovery_native_work_not_idle')
            time.sleep(.05)
        with self.lock:
            if self.stopped.is_set():
                raise KeyboardInterrupt('user_stopped')
            if hasattr(self.nav, 'save_failure'):
                self.nav.save_failure('before_queue_recovery')
            failed_row = getattr(self.nav, 'output', None) if task_id == 'MOD-06' else None
            self.set_output(output)
            # Module.stop sets Navigator.cancelled, independently of the UI
            # stop flag. Only the module cancellation is reset after idle.
            self.nav.cancelled = False
            self.nav.module_deadline = time.monotonic()+60
        if task_id in ('MOD-06', 'MOD-10', 'MOD-11'):
            from modules.daily_actions.maa_port import MaaDailyActionsPort
            from .storage import atomic_json, now
            from shared.evidence import checkpoint
            if all(self.nav.recognize(self.nav.capture(f'daily-recovery-list-{i}')) == 'secret'
                   for i in range(2)):
                self.nav.check_stop()
                checkpoint(self.nav, 'recovery_final_state')
                result = dict(status='recovered', reason='daily_list_observed', final_state='secret',
                              actions=[], observed_at=now(), evidence=str(output))
            else:
                profile = read_json(ROOT/'modules'/task_id.lower().replace('-', '_')/'profile.json')
                continuation = self._finish_current_summon(failed_row, output, profile) if task_id == 'MOD-06' else None
                main = continuation['final_state'] if continuation else MaaDailyActionsPort(self.nav, profile).recover_main()
                self.nav.check_stop()
                final = self.nav.ensure_state('secret')
                reason = 'summon_continuation_then_daily_list' if continuation else 'daily_actions_main_then_daily_list'
                result = dict(status='recovered', reason=reason,
                              main_state=main, final_state=final, observed_at=now(), evidence=str(output))
                if continuation:
                    result.update(original_result=str(Path(failed_row)/'result.json'), continuation=continuation)
            atomic_json(output/'recovery.json', result)
            return result
        if task_id == 'MOD-02':
            # Top-level world events must not select training room suffix 02.
            from modules.mod_02.maa_port import MaaWorldEventPort
            from .storage import atomic_json, now
            profile = read_json(ROOT/'modules/mod_02/profile.json')
            main = MaaWorldEventPort(self.nav, profile).return_home()
            final = self.nav.ensure_state('secret')
            result = dict(status='recovered', reason='world_event_home_then_daily_list',
                          main_state=main, final_state=final, observed_at=now(), evidence=str(output))
            atomic_json(output/'recovery.json', result)
            return result
        if task_id == 'MOD-05':
            from modules.mod_05.maa_port import MaaArenaPort
            from .storage import atomic_json, now
            profile = read_json(ROOT/'modules/mod_05/profile.json')
            main = MaaArenaPort(self.nav, profile).return_main()
            final = self.nav.ensure_state('secret')
            result = dict(status='recovered', reason='arena_main_then_daily_list',
                          main_state=main, final_state=final, observed_at=now(), evidence=str(output))
            atomic_json(output/'recovery.json', result)
            return result
        if task_id == 'MOD-07':
            # MOD-07 must never select Eternal Temple's suffix-07 profile.
            from modules.mod_07.maa_port import MaaFatePort
            from .storage import atomic_json, now
            # A failed entry may still be on the daily list. Confirm it with
            # two fresh frames instead of leaving and re-entering that page.
            if all(self.nav.recognize(self.nav.capture(f'fate-recovery-list-{i}')) == 'secret'
                   for i in range(2)):
                if self.stopped.is_set():
                    raise KeyboardInterrupt('user_stopped')
                self.nav.check_stop()
                from shared.evidence import checkpoint
                checkpoint(self.nav, 'recovery_final_state')
                result = dict(status='recovered', reason='daily_list_observed',
                              final_state='secret', actions=[], observed_at=now(), evidence=str(output))
                atomic_json(output/'recovery.json', result)
                return result
            profile = read_json(ROOT/'modules/mod_07/profile.json')
            main = MaaFatePort(self.nav,profile).return_main()
            final = self.nav.ensure_state('secret')
            result = dict(status='recovered',reason='fate_main_then_daily_list',
                          main_state=main,final_state=final,observed_at=now(),evidence=str(output))
            atomic_json(output/'recovery.json',result)
            return result
        return QueueRecovery(self.nav,task_id,self.stopped).run()

    def __exit__(self, *exc):
        if self.nav is not None:
            # Always quiesce native work BEFORE the common device lease is released.
            job = self.nav.tasker.post_stop()
            deadline = time.monotonic() + 5
            def idle():
                return job.done and not self.nav.tasker.running
            while not idle() and time.monotonic() < deadline:
                time.sleep(.05)
            if not idle():
                # Keep ownership until native termination, never allow another UI
                # to enter while this Tasker may still issue game input.
                self.emit("stop_wait", reason="MaaFramework尚未确认停止，继续保留设备锁")
                while not idle():
                    time.sleep(.1)
            try:
                if (self.android_report is not None and self.queue_drained
                        and not self.stopped.is_set() and exc[0] is None):
                    self.nav.module_deadline = float("inf")
                    self.nav.module_stopped = self.stopped
                    if self.nav.ld_capture is not None:
                        self.nav.ld_capture.close()
                        self.nav.ld_capture = None
                    try:
                        # LD launch and shutdown belong to the same session,
                        # independent of which task last owned the navigator.
                        self.nav.output = self.output
                        self.nav.android_startup.finish()
                    except Exception as error:
                        # A host exit failure cannot invalidate game receipts.
                        self.android_report['close_error'] = str(error)
                        self.emit('android_status', message=f'未确认雷电关闭 · {error}')
            finally:
                self.nav.close()


def discover_devices(client_type='android'):
    if client_type == 'windows':
        from shared.windows_client import discover_windows
        return discover_windows()
    if client_type != 'android':
        raise ValueError(f'未知客户端类型：{client_type}')
    from maa.toolkit import Toolkit
    config = read_config()
    return [dict(name=d.name, device_id=d.address, adb_path=str(d.adb_path))
            for d in Toolkit.find_adb_devices(config["adb_path"])]
