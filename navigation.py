"""Recognize floating city, world map and secret list using MaaFW."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import time
import tempfile
from zoneinfo import ZoneInfo

from maa.controller import AdbController, CustomController
from maa.define import MaaAdbInputMethodEnum, MaaAdbScreencapMethodEnum
from maa.library import Library
from maa.pipeline import JTemplateMatch, JOCR
from maa.resource import Resource
from maa.tasker import Tasker
from maa.toolkit import Toolkit
from framework_runtime import AndroidDeviceLease, enable_framework_shell, parse_display, require_target_display
from runner.storage import read_config
from runner.clients import WINDOWS_DEVICE_ID, is_windows_client
from shared.evidence import EvidenceStore, EvidenceTasker, RecognitionJob, atomic_bytes, checkpoint, read_color_image

ROOT = Path(__file__).resolve().parent


class NavigationError(RuntimeError):
    pass


def lower_card_swipes(nav, swipes):
    """Reach the last cards faster on PC while preserving each search budget."""
    if not is_windows_client(nav):
        return swipes
    # Leaving a stage can reset the game list to the top without any input.
    # Use the full list for the first drag. Keep the original short gestures
    # for a partial landing and subtract the extra travel from the tail.
    remaining = sum(y - end for _, y, _, end, _ in swipes)
    plan = []
    for index, gesture in enumerate(swipes):
        if remaining <= 0:
            break
        x, y, target_x, end, ms = (650, 620, 650, 120, 300) if not index else gesture
        distance = min(y - end, remaining)
        plan.append((x, y, target_x, y - distance, ms))
        remaining -= distance
    return plan


def device_adb_path(config):
    if config.get("adb_path"):
        return config["adb_path"]
    for device in Toolkit.find_adb_devices():
        if device.address == config["address"]:
            return str(device.adb_path)
    raise NavigationError("未找到所选模拟器。请启动雷电，刷新设备并选择地址，或手动选择 adb.exe。")


class ImageController(CustomController):
    """Read-only controller for offline fixtures; cannot send input to a device."""
    def __init__(self, path):
        self.image = read_color_image(path)
        if self.image is None:
            raise NavigationError(f"Cannot read image: {path}")
        super().__init__()

    def connect(self):
        return True

    def request_uuid(self):
        return "langrisser-offline"

    def screencap(self):
        return self.image

    def deny_input(self, *args):
        return False

    start_app = stop_app = click = swipe = deny_input
    touch_down = touch_move = touch_up = deny_input
    click_key = input_text = key_down = key_up = deny_input


class Navigator:
    # Passive connection checks never supply a startup coordinator.
    android_startup = None
    windows_startup = None

    def __init__(self, config, output, offline=False):
        self.config, self.output = config, Path(output)
        self._offline_output = tempfile.TemporaryDirectory(prefix='langrisser-offline-') if offline else None
        if self._offline_output:
            self.output = Path(self._offline_output.name)
        self.output.mkdir(parents=True, exist_ok=True)
        self.evidence_store = EvidenceStore(self.output, mode='offline' if offline else config.get('evidence_mode','normal'), source=offline or None, config=config)
        self.events = []
        self.last_image = None
        self.lease = None
        self.ld_capture = None
        self.game_window = None
        self._windows_mapping_verified = False
        self.offline = bool(offline)
        self.cancelled = False
        for key in ("job_timeout_seconds", "state_timeout_seconds", "poll_seconds"):
            if not 0 < config[key] <= 120:
                raise NavigationError(f"Invalid {key}")
        if not 1 <= config["stable_samples"] <= 5 or not 1 <= config["max_transitions"] <= 2:
            raise NavigationError("Require 1..5 stable samples and 1..2 allowed transitions")
        Toolkit.init_option(str(self.output), dict(logging=not bool(offline), save_draw=False, recording=False))
        try:
            self._connect(config, offline)
        except BaseException:
            if hasattr(self, "tasker"):
                self.tasker.post_stop()
            self.close()
            raise

    def _connect(self, config, offline):
        if offline:
            self.controller = ImageController(offline)
        elif config["address"] == WINDOWS_DEVICE_ID:
            from shared.windows_client import GameController, GameWindow, cpu_inference_requested, windows_lease
            self.lease = windows_lease()
            if self.windows_startup:
                self.windows_startup.prepare_host()
            self.game_window = GameWindow()
            if self.windows_startup:
                self.windows_startup.verify_window(self.game_window)
            before = self.game_window.prepare()
            self.record("windows_client", title="梦幻模拟战", executable=self.game_window.identity.image.name,
                        original_client=before, client=self.game_window.target, logical=[1280, 720],
                        capture="FramePool", input="Seize")
            self.controller = GameController(self.game_window, self.wait, self.check_stop)
        else:
            self.lease = AndroidDeviceLease(ROOT / "runs", config["address"])
            startup = self.android_startup
            adb_path = (startup.prepare_host() if startup else None) or device_adb_path(config)
            self.adb_path = adb_path
            self.controller = AdbController(
                adb_path, config["address"],
                screencap_methods=(MaaAdbScreencapMethodEnum.Encode | MaaAdbScreencapMethodEnum.RawWithGzip
                                   | MaaAdbScreencapMethodEnum.RawByNetcat),
                input_methods=MaaAdbInputMethodEnum.AdbShell,
            )
        self.resource = Resource()
        if self.game_window is not None and cpu_inference_requested(Library.version()):
            # A measured local preference. Other machines keep Maa's automatic
            # provider, including when the installed binding declines the CPU.
            try:
                selected_cpu = self.resource.use_cpu()
            except (OSError, RuntimeError):
                selected_cpu = False
            if not selected_cpu:
                # set_inference sets provider and device separately.
                self.resource = Resource()
            self.record("windows_inference", requested="cpu", selected="cpu" if selected_cpu else "maa_auto")
        self.wait(self.resource.post_bundle(ROOT / "resource"), "load_resource")
        self.pipeline = json.loads((ROOT / "resource/pipeline/navigation.json").read_text(encoding="utf-8"))
        if config["address"] == WINDOWS_DEVICE_ID:
            # PC glyph rasterization differs on these bottom-bar labels. Share
            # each alternative with the matching observation and native action.
            updates = {}
            for name in ("HomeSecret", "ClickSecret", "WorldFloatingCity", "ClickFloatingCity"):
                original = self.pipeline[name]["template"]
                templates = [original, original.replace(".png", "_windows.png")]
                self.pipeline[name]["template"] = templates
                updates[name] = {"template": templates, "threshold": [self.pipeline[name]["threshold"]] * 2}
            if not self.resource.override_pipeline(updates):
                raise NavigationError("无法加载 Windows 浮空城和世界地图导航模板。")
        self.tasker = Tasker()
        Tasker.set_save_draw(False)
        Tasker.set_recording(False)
        Tasker.set_save_on_error(False)
        if not self.tasker.bind(self.resource, self.controller):
            raise NavigationError("Cannot bind MaaFW")
        self.tasker = EvidenceTasker(self.tasker, self.evidence_store)
        self.record("runtime", version=Library.version(), address=config["address"], offline=bool(offline))
        if self.android_startup is not None:
            self.android_startup.connect()
        else:
            self.wait(self.controller.post_connection(), "connect")
        if not self.tasker.inited:
            raise NavigationError("MaaFW not initialized")
        # An Android launcher can be portrait. Execute-mode finishes the
        # display check and calibrates fast capture once the game is ready.
        if not offline and self.android_startup is None:
            self.verify_environment()
            if self.game_window is None:
                self.enable_ld_capture()

    def enable_ld_capture(self):
        from shared.ld_capture import make_ld_capture
        self.ld_capture = make_ld_capture(self, self.adb_path, self._adb_frame)

    def verify_environment(self):
        if getattr(self, 'game_window', None) is not None:
            self.check_stop()
            self.game_window.verify()
            # The first frame establishes Maa's raw-to-logical mapping. Every
            # later FramePool capture still validates its own raw dimensions,
            # and every input checks the live HWND, PID, size and exposure.
            # A separate image here used to displace the recognized evidence
            # just before the action without ever being recognized itself.
            if not self._windows_mapping_verified:
                self.capture("environment-screen")
            width, height = self.controller.resolution
            if (width, height) != self.game_window.target:
                raise NavigationError(f"MaaFramework 截图原始尺寸 {width}×{height} 与 Windows 游戏客户区不同。")
            self._windows_mapping_verified = True
            display = dict(width=width, height=height, logical_width=1280, logical_height=720)
            self.record("environment", client="windows", display=display)
            return display
        display = self.verify_android_display()
        self.capture("environment-screen")
        return display

    def verify_android_display(self):
        enable_framework_shell()
        command = "wm size && wm density"
        output = self.wait(self.controller.post_shell(command, timeout=10000), command).get()
        display = parse_display(output)
        self.record("environment", display=display, raw={command: output})
        require_target_display(display)
        return display

    def close(self):
        if getattr(self, '_closed', False):
            return
        self._closed = True
        try:
            if hasattr(self, 'evidence_store'):
                self.evidence_store.close()
                if not self.offline and self.evidence_store.root.is_relative_to((ROOT/'runs').resolve()):
                    from shared.evidence_retention import prune_diagnostics
                    prune_diagnostics(ROOT/'runs')
        finally:
            try:
                if getattr(self, 'ld_capture', None) is not None:
                    self.ld_capture.close()
            finally:
                try:
                    if getattr(self, 'game_window', None) is not None:
                        try:
                            if hasattr(self, 'controller'):
                                self.controller.release_input()
                        finally:
                            self.game_window.close()
                finally:
                    if self.lease:
                        self.lease.close()
                    if getattr(self, '_offline_output', None):
                        self._offline_output.cleanup()

    def stop(self):
        self.cancelled = True
        self.tasker.post_stop()
        self.save_failure('stopped')

    def save_failure(self, reason):
        try:
            return self.evidence_store.failure(reason)
        except Exception as error:
            # A storage failure must never prevent native stop or replace the
            # original task error. Surface it separately in the event stream.
            try:
                self.record('evidence_storage_error', reason=str(error), original=str(reason))
            except OSError:
                # record() already keeps the event in memory. A full disk must
                # not mask the original task failure with a logging failure.
                pass
            return []

    def check_stop(self):
        if self.cancelled:
            raise KeyboardInterrupt("user_stopped")

    def record(self, event, **values):
        row = {"time": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(), "event": event, **values}
        self.events.append(row)
        with (self.output / "events.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def wait(self, job, operation):
        if isinstance(job, RecognitionJob):
            job.label = operation
        if job.job_id <= 0:
            raise NavigationError(f"{operation}: invalid MaaFW job")
        start = time.monotonic()
        end = start + self.config["job_timeout_seconds"]
        # Most template jobs finish in a few milliseconds. A flat 50 ms
        # polling interval adds that delay to each recognition on every frame.
        delay = 0.002
        windows = getattr(self, 'game_window', None) is not None
        while not job.done:
            self.check_stop()
            now = time.monotonic()
            if now >= end:
                if hasattr(self, "tasker"):
                    self.tasker.post_stop()
                raise NavigationError(f"{operation}: timeout")
            time.sleep(min(delay, end - now))
            # FramePool and its guarded outer controller each have an async
            # job. Avoid paying a 32/50 ms timer twice for a short operation.
            cap = 0.004 if windows and now - start < 0.12 else 0.05
            delay = min(cap, delay * 2)
        if not job.succeeded:
            reason = self.controller.take_failure() if getattr(self, 'game_window', None) else None
            if reason:
                raise NavigationError(f"{operation}: {reason}")
            raise NavigationError(f"{operation}: failed")
        return job

    def _adb_frame(self):
        job = self.wait(self.controller.post_screencap(), "screencap")
        image = self.controller.cached_image
        if image is None:
            raise NavigationError("MaaFW returned no screenshot")
        return image, job.job_id

    def capture(self, name, *, allow_portrait=False):
        self.check_stop()
        if self.evidence_store.output != self.output.resolve():
            self.evidence_store.set_output(self.output)
        sidecar = getattr(self, 'ld_capture', None)
        image, job_id = sidecar.capture() if sidecar is not None else self._adb_frame()
        self.last_image = self.evidence_store.capture(image, name, job_id)
        if allow_portrait and self.last_image.shape[:2] == (1280, 720):
            return self.last_image
        if self.last_image.shape[:2] != (720, 1280):
            raise NavigationError("Game must be landscape: expected MaaFW 1280x720 screenshot")
        return self.last_image

    def screenshot(self, name):
        """Explicit full-frame export for legacy sampling tools only."""
        image = self.capture(name)
        if not self.offline:
            # Reviewed samplers still refer to their user-selected filenames.
            target = self.output/(name+'.png')
            self.evidence_store.persist(self.evidence_store.latest, 'explicit_sample:'+name,
                                        full=True, export_target=target)
        return image

    def recognize(self, image):
        if image is None or image.shape[:2] != (720, 1280):
            raise NavigationError("Recognition requires normalized 1280x720 BGR image")
        hits = {}
        # Every anchor sees the same frame; multiple anchors must agree on one page.
        anchors = {"home": ("HomeHeroes", "HomeWorld", "HomeSecret"),
                   "world": ("WorldFloatingCity", "WorldSecret", "WorldHeroes"),
                   "secret": ("SecretTitle", "SecretDaily")}
        matched = []
        for candidate, names in anchors.items():
            for name in names:
                node = self.pipeline[name]
                templates = node["template"] if isinstance(node["template"], list) else [node["template"]]
                params = JTemplateMatch(template=templates, roi=tuple(node["roi"]), threshold=[node["threshold"]] * len(templates))
                job = self.wait(self.tasker.post_recognition("TemplateMatch", params, image), name)
                detail = job.get()
                reco = detail.nodes[0].recognition if detail and detail.nodes else None
                hits[name] = bool(reco and reco.hit)
                if not hits[name]:
                    break
            else:
                matched.append(candidate)
        state = matched[0] if len(matched) == 1 else "unknown"
        self.record("recognition", state=state, anchors=hits)
        return state

    def stable_state(self, target=None):
        end = time.monotonic() + self.config["state_timeout_seconds"]
        previous, count = None, 0
        while time.monotonic() < end:
            state = self.recognize(self.capture("latest"))
            count = count + 1 if state == previous else 1
            previous = state
            if state != "unknown" and count >= self.config["stable_samples"] and (target is None or state == target):
                return state
            time.sleep(self.config["poll_seconds"])
        raise NavigationError(f"State timeout: expected {target or 'known page'}, last={previous}")

    def ensure_state(self, target):
        self.check_stop()
        if target not in ("home", "world", "secret"):
            raise NavigationError(f"Unsupported destination: {target}")
        current = self.stable_state()
        self.check_stop()
        if current == target:
            self.record("already_at_target", state=target, clicks=0, evidence=self.evidence_store.latest)
            return target
        routes = {("home", "secret"): ("EnsureSecret", {"secret"}),
                  ("world", "secret"): ("EnsureWorldSecret", {"secret"}),
                  ("world", "home"): ("EnsureFloatingCity", {"home"}),
                  ("home", "world"): ("EnsureWorld", {"world"})}
        for step in range(self.config["max_transitions"]):
            if current == "secret":
                entry, allowed = "ExitSecret", {"home", "world"}
            elif (current, target) in routes:
                entry, allowed = routes[current, target]
            else:
                raise NavigationError(f"No verified route from {current} to {target}")
            self.check_stop()
            if not self.offline:
                self.verify_environment()
            job = self.wait(self.tasker.post_task(entry), entry)
            detail = job.get()
            self.record("pipeline", entry=entry, task_id=job.job_id,
                        nodes=[n.name for n in detail.nodes] if detail else [])
            # Secret back can return to either parent; recognize it before routing again.
            final = self.stable_state()
            if final not in allowed or final == current:
                raise NavigationError(f"Unexpected navigation result: {current} -> {final}")
            self.check_stop()
            if final == target:
                self.record("target_verified", state=final, clicks=step+1, evidence=self.evidence_store.latest)
                return final
            current = final
        raise NavigationError(f"Navigation budget exhausted: target={target}, last={current}")

    def template_hits(self, image, template, roi, threshold=0.95):
        detail = self.wait(self.tasker.post_recognition("TemplateMatch", JTemplateMatch(
            template=[template], roi=tuple(roi), threshold=[threshold]), image), "NAV02-anchor").get()
        reco = detail.nodes[0].recognition if detail and detail.nodes else None
        return list(reco.filtered_results) if reco and reco.hit else []

    def daily_list_at_top(self, image):
        hits = self.template_hits(image, "mod_01_01/brother_card.png", (390, 115, 285, 90), .9)
        if len(hits) > 1:
            raise NavigationError("NAV02_top_card_ambiguous")
        return bool(hits)

    def card_search_swipes(self, reset_swipe, reset_count, search_swipe, search_count):
        """The caller checks its card on a fresh list frame before each swipe."""
        for _ in range(reset_count):
            if self.daily_list_at_top(self.last_image):
                break
            yield reset_swipe
        for _ in range(search_count):
            yield search_swipe

    def ensure_daily_list(self, reset_top=True):
        """NAV-02: recognize the secret shell, select 日常, and bound a top reset.

        Only the shared queue uses this new entry. Legacy module routing remains
        unchanged. No guessed back key, tab coordinate or unbounded scroll.
        """
        self.check_stop()
        origin_frames = [self.capture(f"nav02-origin-{i}") for i in range(2)]
        states = [self.recognize(frame) for frame in origin_frames]
        if states[0] != states[1]:
            raise NavigationError("NAV02_origin_unstable")
        if states[0] in ("home", "world"):
            self.verify_environment()
            entry = "EnsureSecret" if states[0] == "home" else "EnsureWorldSecret"
            self.check_stop()
            self.wait(self.tasker.post_task(entry), entry)
            origin_frames = None  # Input invalidates observations of the previous page.
            states = []
        return self.finish_daily_entry(reset_top, origin_frames, states)

    def finish_daily_entry(self, reset_top, origin_frames=None, states=None):
        """Verify a newly entered daily list or reuse an untouched origin pair."""
        if states is None:
            states = []
        # On a non-daily tab the normal secret-state anchors do not match.
        # Require the title AND a unique daily-tab OCR match on two frames.
        # Both LDPlayer and PC can show the title before the right-hand tab
        # slides fully into view. Only poll fresh frames after a transition
        # we just dispatched. Never replay the entry or reuse an origin pair.
        entering = origin_frames is None
        deadline = time.monotonic() + min(2.0, self.config["state_timeout_seconds"])
        stable = attempt = 0
        while stable < 2:
            self.check_stop()
            image = origin_frames[attempt] if origin_frames is not None else self.capture(f"nav02-shell-{attempt}")
            attempt += 1
            title_count = len(self.template_hits(image, "secret_title.png", (1045, 0, 235, 100), .9))
            reason = "NAV02_secret_shell_unverified"
            count = title_count
            if title_count == 1:
                detail = self.wait(self.tasker.post_recognition("OCR", JOCR(
                    expected=["^日常活动$"], roi=(1035, 175, 245, 115), threshold=.8), image), "NAV02-daily-tab").get()
                reco = detail.nodes[0].recognition if detail and detail.nodes else None
                count = len(reco.filtered_results) if reco and reco.hit else 0
                reason = "NAV02_daily_tab_missing_or_ambiguous"
            if count == 1:
                if origin_frames is None:
                    states.append(self.recognize(image))
                stable += 1
            elif count > 1 or not entering or time.monotonic() >= deadline:
                raise NavigationError(reason)
            else:
                stable = 0
                states.clear()
                time.sleep(min(.12, self.config["poll_seconds"]))
        shell_state = states[-1]
        if shell_state != "secret":
            self.record('daily_tab_switch',source_state=shell_state,target='daily',
                        evidence=self.evidence_store.latest)
            pipeline = {
                "NAV02_Entry": {"next": ["NAV02_Daily"], "timeout": 3000, "post_delay": 0},
                "NAV02_Daily": {"recognition": "OCR", "expected": "^日常活动$",
                                "roi": [1035, 175, 245, 115], "threshold": .8,
                                "action": "Click", "next": [], "post_delay": 600},
            }
            self.verify_environment()
            self.check_stop()
            self.wait(self.tasker.post_task("NAV02_Entry", pipeline), "NAV02_Daily")
        required = self.config["stable_samples"]
        if len(states) < required or any(state != "secret" for state in states[-required:]):
            self.stable_state("secret")
        if reset_top:
            for i in range(7):
                image = self.capture(f"nav02-top-{i}")
                if self.daily_list_at_top(image):
                    self.record("daily_list_ready", top_verified=True, reset_swipes=i)
                    return "secret"
                if i == 6:
                    raise NavigationError("NAV02_top_checkpoint_not_found")
                self.verify_environment()
                self.check_stop()
                self.wait(self.controller.post_swipe(650, 220, 650, 600, 550), "NAV02-reset-top")
                time.sleep(.6)
                self.stable_state("secret")
        return "secret"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--target", choices=["home", "world", "secret"], help="home=floating city; world=map; omit for recognition only")
    parser.add_argument("--image", type=Path, help="Offline recognition, never clicks")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.image and args.target:
        parser.error("--image and --target cannot be combined")
    output = args.output or ROOT / "runs" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    output.mkdir(parents=True, exist_ok=True)
    nav, code = None, 0
    result = {"task": "NAV-01", "target": args.target, "success": False}
    try:
        config = json.loads(args.config.read_text(encoding="utf-8-sig")) if args.config else read_config()
        nav = Navigator(config, output, offline=args.image)
        state = nav.recognize(nav.controller.image) if args.image else nav.ensure_state(args.target) if args.target else nav.stable_state()
        result.update(state=state, success=state != "unknown")
        if state == "unknown":
            code = 2
    except (Exception, KeyboardInterrupt) as error:
        code = 130 if isinstance(error, KeyboardInterrupt) else 1
        result.update(reason="user_stopped" if code == 130 else str(error))
        if nav:
            nav.tasker.post_stop()
            if nav.last_image is not None:
                nav.save_failure(str(error))
            nav.record("stopped", **result)
    result["evidence"] = str(output.resolve())
    if nav:
        nav.close()
    (output / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
