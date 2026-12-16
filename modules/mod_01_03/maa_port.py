"""MaaFramework-only adapter. Empty/unreviewed profiles cannot send game input."""
from shared.evidence import capture, reference, checkpoint, protect, keep_recent, derived, evidence_boundary
from shared.provenance import asset_matches
import re
import time

import cv2
from maa.pipeline import JOCR, JTemplateMatch
from framework_runtime import TARGET_DISPLAY
from navigation import ROOT
from runner.clients import is_windows_client
from shared.target_contract import confirmation_level
from shared.refill import interrupt_batch_wait_on_refill
from .engine import Snapshot, TrialFailure, parse_reward

PREFIX = "MOD_01_03_"


def validate_profile(profile, consuming=False):
    if (profile.get("task_id") != "MOD-01-03" or profile.get("target_level") != 75
            or profile.get("verified_environment") != TARGET_DISPLAY
            or profile.get("preview_ready") is not True):
        raise TrialFailure("trial_real_ui_profile_required")
    if not profile.get("captures"):
        raise TrialFailure("trial_real_captures_required")
    for capture in profile["captures"]:
        path = ROOT / capture["path"]
        if not asset_matches(ROOT, path, capture["sha256"]):
            raise TrialFailure("capture_missing_or_changed")
    if (profile.get("reward_mode") != "daily_rewards_to_zero"
            or (profile.get("target_mode") != "fixed" and (type(profile.get("reward_total")) is not int or profile["reward_total"] < 1))):
        raise TrialFailure("trial_reward_samples_required")
    if profile.get("target_mode") != "fixed" and not profile.get("actual_stage_pattern"):
        raise TrialFailure("trial_stage_samples_required")
    if profile.get("actual_stage_pattern"):
        re.compile(profile["actual_stage_pattern"])
    selectors = {"card", "trial", "level_label", "level", "ball", "menu", "list_reward",
                 "trial_reward", "trial_stamina", "menu_reward", "menu_stamina"}
    actions = {"enter", "ball", "close_menu", "back"}
    if consuming:
        if (profile.get("consume_ready") is not True
                or type(profile.get("stamina_cost")) is not int or profile["stamina_cost"] <= 0
                or profile.get("repeat_path") != "direct_result"
                or (profile.get("target_mode") != "fixed" and not profile.get("actual_stage_pattern"))):
            raise TrialFailure("trial_consumption_ui_or_cost_unverified")
        selectors |= {"confirmation", "confirmation_stage", "confirmation_level", "confirmation_reward", "confirmation_stamina",
                      "result", "result_reward", "result_stamina", "confirmation_cost", "result_cost",
                      "confirmation_stamina_icon", "result_stamina_icon"}
        actions |= {"sweep", "confirm", "repeat", "dismiss_result", "cancel_confirmation"}
    for key in selectors:
        spec = profile.get("selectors", {}).get(key, {})
        if spec.get("recognition") not in ("OCR", "TemplateMatch") or "roi" not in spec:
            raise TrialFailure("selector_not_reviewed: " + key)
    for key in actions:
        spec = profile.get("actions", {}).get(key, {})
        if (spec.get("recognition") != "TemplateMatch" or spec.get("action") != "Click"
                or not spec.get("template") or "roi" not in spec):
            raise TrialFailure("action_not_reviewed: " + key)
    permitted_exits = {
        "menu": {"close_menu"}, "trial": {"back"},
        "result": {"dismiss_result"}, "confirmation": {"cancel_confirmation"},
    }
    for start in ({"menu"} | ({"confirmation", "result"} if consuming else set())):
        phase = start
        path = profile.get("exit_paths", {}).get(start)
        if not isinstance(path, list) or not 1 <= len(path) <= 4:
            raise TrialFailure("exit_paths_not_reviewed")
        for step in path:
            if (step.get("action") not in permitted_exits.get(phase, set())
                    or step.get("action") not in profile["actions"]
                    or step.get("to") not in {"trial", "menu", "secret"}):
                raise TrialFailure("exit_transition_not_reviewed")
            phase = step["to"]
        if phase != "secret":
            raise TrialFailure("exit_must_end_at_secret")


class MaaTrialPort:
    def __init__(self, nav, profile, stopped, journal=None):
        self.nav, self.profile, self.stopped, self.journal = nav, profile, stopped, journal
        self.phase, self.sequence, self.actual_stage = "unknown", 0, None
        self.reserved = None
        self.reward_total = profile.get("reward_total")

    def guard(self):
        if self.stopped.is_set():
            raise KeyboardInterrupt()
        self.nav.check_stop()

    def frame(self, label):
        self.guard()
        self.sequence += 1
        image = capture(self.nav, f"{self.sequence:03d}-{label}")
        self.proof = reference(self.nav, image)
        return image

    def one(self, key, image):
        self.guard()
        spec = dict(self.profile["selectors"][key])
        kind = spec.pop("recognition")
        scale = spec.pop("scale", 1)
        if scale != 1:
            if kind != "OCR" or type(scale) is not int or not 2 <= scale <= 4:
                raise TrialFailure("selector_scale_invalid: " + key)
            x, y, w, h = spec["roi"]
            image = derived(self.nav, cv2.resize(image[y:y + h, x:x + w], (w * scale, h * scale)), image, (x, y, (x + w)-(x), (y + h)-(y)))
            spec["roi"] = (0, 0, w * scale, h * scale)
        params = JOCR(**spec) if kind == "OCR" else JTemplateMatch(**spec)
        detail = self.nav.wait(self.nav.tasker.post_recognition(kind, params, image), PREFIX + key).get()
        reco = detail.nodes[0].recognition if detail and detail.nodes else None
        self.nav.record("trial_recognition", selector=key, detail=reco.raw_detail if reco else None)
        if not reco or not reco.hit or len(reco.filtered_results) != 1:
            raise TrialFailure("recognition_missing_or_ambiguous: " + key)
        return reco.filtered_results[0]

    def text(self, key, image):
        value = getattr(self.one(key, image), "text", None)
        if not isinstance(value, str) or not value.strip():
            raise TrialFailure("ocr_text_missing: " + key)
        return value.strip()

    def action(self, key):
        self.guard()
        if self.nav.offline:
            raise TrialFailure("offline_input_forbidden")
        self.nav.verify_environment()
        entry, click = PREFIX + key + "_Entry", PREFIX + key + "_Click"
        spec = self.profile["actions"][key]
        delay = 0 if is_windows_client(self.nav) and key in ("enter", "ball", "sweep") else 800
        pipeline = {entry: dict(next=[click], timeout=3000, pre_delay=0, post_delay=0),
                    click: dict(**spec, next=[], pre_delay=0, post_delay=delay)}
        self.guard()
        self.nav.record("trial_action", action=key)
        detail = self.nav.wait(self.nav.tasker.post_task(entry, pipeline), click).get()
        if not detail or not any(node.name == click for node in detail.nodes):
            raise TrialFailure("action_not_completed: " + key)

    def wait_page(self, key):
        end = time.monotonic() + self.nav.config["state_timeout_seconds"]
        stable = 0
        while time.monotonic() < end:
            self.guard()
            image = self.frame("wait-" + key)
            try:
                self.one(key, image)
                stable += 1
            except TrialFailure:
                stable = 0
                if key in ("confirmation", "result"):
                    interrupt_batch_wait_on_refill(self, 3, image)
            if stable >= self.nav.config["stable_samples"]:
                self.phase = key
                return
            time.sleep(self.nav.config["poll_seconds"])
        raise TrialFailure("page_timeout: " + key)

    def validate_rules(self, consuming):
        validate_profile(self.profile, consuming)
        if consuming:
            if self.journal is None:
                raise TrialFailure("persistent_journal_required")
            self.journal.require_reconciled()

    @evidence_boundary("verify_list")
    def verify_list(self):
        self.guard()
        self.nav.stable_state("secret")
        self.one("card", self.frame("list"))
        self.phase = "secret"

    def ensure_list(self):
        self.nav.ensure_state("secret")
        self.verify_list()

    def reward(self, text):
        if self.profile.get('target_mode') == 'fixed' and self.reward_total is None:
            pattern=r'\s*(\d+)\s*/\s*([1-3])\s*' if self.profile.get('reward_check_mode')=='batch' else r'\s*(\d+)\s*/\s*([12])\s*'
            match = re.fullmatch(pattern, text)
            if not match:
                raise TrialFailure('reward_invalid')
            self.reward_total = int(match[2])
        return parse_reward(text, self.reward_total)

    @evidence_boundary("list_reward")
    def list_reward(self):
        self.verify_list()
        values = []
        for _ in range(2):
            image = self.frame("list-reward")
            self.one("card", image)
            values.append(self.reward(self.text("list_reward", image)))
        if values[0] != values[1]:
            raise TrialFailure("list_reward_unstable")
        return values[0]

    def target(self, image):
        self.one("trial", image)
        if self.text("level_label", image) != "难度等级":
            raise TrialFailure("level_label_changed")
        row = self.one("level", image)
        if not re.fullmatch(r"[Ll][Vv][.．]?\s*75", row.text.strip()):
            raise TrialFailure("target_not_lv75")
        ball = self.one("ball", image)
        rx, ry, rw, rh = row.box
        bx, by, bw, bh = ball.box
        if bx <= rx + rw or not (max(ry, by) < min(ry + rh, by + bh)):
            raise TrialFailure("lv75_ball_row_mismatch")
        if self.profile.get("target_mode") == "fixed":
            self.actual_stage = "Lv75扫荡"
        return self.actual_stage

    def enter_trial(self, *, list_verified=False):
        if list_verified:
            image = self.frame("before-enter-trial")
            if self.nav.recognize(image) != "secret":
                raise TrialFailure("entry_list_changed")
            self.one("card", image)
        else:
            self.verify_list()
        self.action("enter")
        self.wait_page("trial")
        self.actual_stage = self.entry_target()
        return self.actual_stage

    def entry_target(self):
        # On Windows the title can settle before the level panel slides in.
        # Retry only the read here. open_menu rechecks a fresh frame before input.
        if not is_windows_client(self.nav):
            return self.target(self.frame("target"))
        config = self.nav.config
        deadline = time.monotonic() + min(2.0, config["state_timeout_seconds"])
        while True:
            self.guard()
            try:
                return self.target(self.frame("target"))
            except TrialFailure as error:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or str(error) not in (
                    "recognition_missing_or_ambiguous: level_label",
                    "recognition_missing_or_ambiguous: level",
                    "recognition_missing_or_ambiguous: ball",
                    "level_label_changed",
                ):
                    raise
                if self.stopped.wait(min(.08, config["poll_seconds"], remaining)):
                    raise KeyboardInterrupt()
                if time.monotonic() >= deadline:
                    raise

    @evidence_boundary("snapshot")
    def snapshot(self, phase):
        values = []
        for _ in range(2):
            image = self.frame(phase + "-state")
            self.one(phase, image)
            if self.profile.get('target_mode') == 'fixed':
                self.one('trial', image)
            if phase == "trial":
                self.target(image)
            reward = self.reward(self.text(phase + "_reward", image))
            stamina = self.text(phase + "_stamina", image)
            match = re.fullmatch(r"(\d+)\s*/\s*(\d+)", stamina)
            if not match or int(match[2]) <= 0:
                raise TrialFailure("stamina_invalid")
            values.append(Snapshot(reward, int(match[1])))
        if values[0] != values[1]:
            raise TrialFailure("counters_unstable")
        return values[0]

    def open_menu(self):
        self.target(self.frame("before-ball"))
        self.action("ball")
        self.wait_page("menu")

    @evidence_boundary("confirmation")
    def confirmation(self, image):
        self.one("confirmation", image)
        if self.profile.get('target_mode') == 'fixed':
            self.one('trial', image)
            # OCR the bounded question, not the dragon-name field. Missing or
            # unknown object names do not participate in the target contract.
            spec = self.profile['selectors']['confirmation_text']
            params = JOCR(**{k:v for k,v in spec.items() if k != 'recognition'})
            detail = self.nav.wait(self.nav.tasker.post_recognition('OCR', params, image), PREFIX+'Question').get()
            rec = detail.nodes[0].recognition if detail and detail.nodes else None
            hits = rec.filtered_results if rec and rec.hit else []
            text = ''.join(h.text for h in sorted(hits, key=lambda h:(round(h.box[1]/15),h.box[0])))
            if not confirmation_level(text, 75) or self.actual_stage != 'Lv75扫荡':
                raise TrialFailure('confirmation_target_or_resources_unverified')
            return
        stage = self.text("confirmation_stage", image)
        level = self.text("confirmation_level", image)
        if (not re.fullmatch(self.profile["actual_stage_pattern"], stage)
                or not re.match(r"^[Ll][Vv][.．]?\s*75\b", level)):
            raise TrialFailure("confirmation_target_or_resources_unverified")
        if self.actual_stage is not None and self.actual_stage != stage:
            raise TrialFailure("stage_changed")
        self.actual_stage = stage

    def stage(self):
        if self.actual_stage is None:
            raise TrialFailure("stage_unverified")
        return self.actual_stage

    def prepare(self, previous, repeated):
        if repeated:
            if self.actual_stage is None or self.phase != "result":
                raise TrialFailure("result_context_missing_no_resume")
        else:
            if self.snapshot("menu") != previous:
                raise TrialFailure("menu_state_changed")
            self.action("sweep")
            self.wait_page("confirmation")
            self.confirmation(self.frame("confirmation-target"))
        current = self.snapshot("result" if repeated else "confirmation")
        if current.reward != previous.reward:
            raise TrialFailure("reward_changed_before_input")
        return current

    def cost(self, current, repeated):
        phase = "result" if repeated else "confirmation"
        image = self.frame("cost")
        self.one(phase, image)
        self.one(phase + "_stamina_icon", image)
        text = self.text(phase + "_cost", image)
        if not re.fullmatch(r"\d+", text) or int(text) != self.profile["stamina_cost"]:
            raise TrialFailure("cost_changed_or_unknown")
        if self.snapshot(phase) != current:
            raise TrialFailure("cost_state_changed")
        return int(text)

    def reserve(self, current, cost):
        token = self.journal.reserve(current, cost, self.proof,
                    target_context=dict(target_mode="fixed", level=75, stage="Lv75扫荡")
                    if self.profile.get("target_mode")=="fixed" else None)
        self.reserved = (current, cost)
        return token

    def consume_once(self, current, repeated):
        phase = "result" if repeated else "confirmation"
        if self.reserved is None or self.reserved[0] != current or self.snapshot(phase) != current:
            raise TrialFailure("reserved_state_changed")
        if not repeated:
            self.confirmation(self.frame("before-confirm"))
        if self.cost(current, repeated) != self.reserved[1]:
            raise TrialFailure("reserved_cost_changed")
        self.action("repeat" if repeated else "confirm")

    def new_result(self, before):
        end = time.monotonic() + self.nav.config["state_timeout_seconds"]
        while time.monotonic() < end:
            self.guard()
            try:
                self.one("result", self.frame("wait-new-result"))
                after = self.snapshot("result")
                if after != before:
                    self.phase = "result"
                    return after
            except TrialFailure:
                pass
            time.sleep(self.nav.config["poll_seconds"])
        raise TrialFailure("new_result_timeout_no_retry")

    def commit(self, token, after):
        if self.snapshot("result") != after:
            raise TrialFailure("proof_changed")
        self.journal.commit(token, after, self.proof)
        self.reserved = None
        return self.proof

    def return_to_list(self):
        # Explicit finite transitions from reviewed local UI; never guess Back counts.
        path = self.profile["exit_paths"].get(self.phase)
        if not isinstance(path, list) or not 1 <= len(path) <= 4:
            raise TrialFailure("exit_path_unverified")
        for step in path:
            self.one(self.phase, self.frame("exit-before"))
            self.action(step["action"])
            if step["to"] == "secret":
                self.verify_list()
            else:
                self.wait_page(step["to"])
        if self.phase != "secret":
            raise TrialFailure("exit_not_secret")

    def stop(self):
        self.nav.stop()
