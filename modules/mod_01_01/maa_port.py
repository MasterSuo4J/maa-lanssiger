"""MaaFW adapter. Unverified UI profiles fail closed before any game input."""
from shared.evidence import capture, reference, evidence_boundary
import json
from navigation import ROOT
from runner.clients import is_windows_client
from shared.provenance import asset_matches
import time
import re

from maa.pipeline import JOCR, JTemplateMatch, JColorMatch
from framework_runtime import TARGET_DISPLAY

from .engine import Cost, Selection, STAGES, SweepFailure
from shared.maa_stamina import MaaStaminaPort
from shared.refill import interrupt_batch_wait_on_refill

PREFIX = "MOD_01_01_"


class MaaGymPort:
    def __init__(self, navigator, profile, stopped):
        self.nav, self.profile, self.stopped = navigator, profile, stopped
        self.sequence = 0
        self.last_reward = None
        self.stamina = MaaStaminaPort(self)
        self.refill_service = None

    def validate_profile(self, list_only=False):
        p = self.profile
        if not p.get("list_ready" if list_only else "ready") or p.get("verified_environment") != TARGET_DISPLAY:
            raise SweepFailure("ui_profile_not_verified: " + p.get("pending", "missing evidence"))
        required = ("list_reward",) if list_only else ("list_reward", "gym", "target_row", "sweep_menu", "confirmation", "cost", "available_stamina", "result", "result_reward", "confirmation_text")
        if any(key not in p["selectors"] for key in required):
            raise SweepFailure("ui_profile_missing_required_selector")
        if not p.get("capture_evidence") or not all(
                asset_matches(ROOT, ROOT / name) for name in p["capture_evidence"]):
            raise SweepFailure("ui_profile_missing_real_captures")
        if list_only:
            return
        if p.get("repeat_path") not in ("confirmation", "result", "detect") or not p.get("return_path"):
            raise SweepFailure("repeat_or_return_path_unverified")
        if p.get("verified_stamina_cost") is None:
            raise SweepFailure("confirmation_cost_not_reviewed")

    def guard(self):
        if self.stopped.is_set():
            self.nav.stop()
            raise KeyboardInterrupt("user_stopped")
        self.nav.check_stop()

    def frame(self, phase):
        self.guard()
        self.sequence += 1
        image = capture(self.nav, f"{self.sequence:03d}-{phase}")
        self.proof = reference(self.nav, image)
        return image

    def recognition(self, key, image):
        spec = self.profile["selectors"][key]
        kind = spec["recognition"]
        params = {k:v for k,v in spec.items() if k != "recognition"}
        if kind == "OCR":
            params = JOCR(**params)
        elif kind == "TemplateMatch":
            params = JTemplateMatch(**params)
        elif kind == "ColorMatch":
            params = JColorMatch(**params)
        else:
            raise SweepFailure("unsupported_framework_recognition")
        detail = self.nav.wait(self.nav.tasker.post_recognition(kind, params, image), PREFIX + key).get()
        reco = detail.nodes[0].recognition if detail and detail.nodes else None
        self.nav.record("module_recognition", task=PREFIX, selector=key,
                        detail=reco.raw_detail if reco else None, hit=bool(reco and reco.hit))
        return reco

    def read_one(self, key, image=None):
        image = self.frame(key) if image is None else image
        reco = self.recognition(key, image)
        if not reco or not reco.hit or len(reco.filtered_results) != 1:
            raise SweepFailure(f"recognition_missing_or_ambiguous: {key}")
        return reco.filtered_results[0]

    def require(self, key, image=None):
        return self.read_one(key, image)

    def text(self, key, image=None):
        value = self.read_one(key, image)
        text = getattr(value, "text", None)
        if not isinstance(text, str) or not text.strip():
            raise SweepFailure(f"ocr_text_missing: {key}")
        return text.strip()

    def action(self, key):
        self.guard()
        self.nav.verify_environment()
        spec = self.profile["actions"].get(key)
        if not spec or spec.get("action") != "Click" or spec.get("recognition") not in ("OCR", "TemplateMatch"):
            raise SweepFailure(f"action_not_verified: {key}")
        # A neutral entry forces recognition of the click node; entry itself cannot click.
        prefix = "SHARED_STAMINA_" if key in ("use_one_hamburger", "close_stamina_menu", "open_stamina_menu") else PREFIX
        entry, click = prefix + key + "_Entry", prefix + key + "_Click"
        # Entry and the blessing ball both wait for the destination after input.
        delay = 0 if is_windows_client(self.nav) and key in ("enter_gym", "blessing_ball") else 500
        pipeline = {entry: {"next": [click], "timeout": 3000, "pre_delay": 0, "post_delay": 0},
                    click: {**spec, "next": [], "pre_delay": 0, "post_delay": delay}}
        (self.nav.output / f"pipeline-{key}.json").write_text(json.dumps(pipeline, ensure_ascii=False, indent=2), encoding="utf-8")
        self.nav.record("module_action_started", task=PREFIX, node=click)
        self.guard()
        self.nav.wait(self.nav.tasker.post_task(entry, pipeline), click)
        self.frame(key + "-after")

    def wait_for(self, key):
        end = time.monotonic() + self.nav.config["state_timeout_seconds"]
        while time.monotonic() < end:
            self.guard()
            image = self.frame("wait-" + key)
            reco = self.recognition(key, image)
            if reco and reco.hit:
                return
            if key in ("debug_confirmation", "result"):
                interrupt_batch_wait_on_refill(self, 1, image)
            time.sleep(self.nav.config["poll_seconds"])
        raise SweepFailure("page_timeout: " + key)

    def ensure_list(self):
        self.validate_profile(list_only=True)
        self.nav.ensure_state("secret")

    @evidence_boundary("verify_list")
    def verify_list(self):
        self.nav.stable_state("secret")

    @evidence_boundary("read_list_reward")
    def read_list_reward(self):
        self.verify_list()
        first = self.text("list_reward")
        second = self.text("list_reward")
        if first != second:
            raise SweepFailure("reward_unstable")
        return second

    def enter_gym(self):
        self.validate_profile()
        self.action("enter_gym")
        self.wait_for("gym")

    def prepare_resume_result(self):
        self.validate_profile()
        self.require("result")

    def selected(self):
        image = self.frame("current-stage")
        found = [(stage, key, rec) for stage, key in self.profile["current_stage_selectors"].items()
                 if (rec := self.recognition(key, image)) and rec.hit]
        if len(found) != 1 or found[0][0] not in STAGES:
            raise SweepFailure("actual_stage_unknown")
        stage, key, rec = found[0]
        if is_windows_client(self.nav):
            # While the left panel slides in, Samson's blue artwork can meet
            # the colour count for several frames. Only a settled blue border
            # spans the full height of the strip inside the card's corners.
            _, top, _, height = self.profile["selectors"][key]["roi"]
            if len(rec.filtered_results) != 1:
                raise SweepFailure("actual_stage_unknown")
            _, y, _, h = rec.filtered_results[0].box
            if y > top + 1 or y + h < top + height - 1:
                raise SweepFailure("actual_stage_unknown: partial_highlight")
        return stage

    def select_stage(self, configured):
        actual = self.selected()
        if configured is None or actual == configured:
            return Selection(actual)
        enabled = self.profile.get("enabled_selectors", {}).get(configured)
        image = self.frame("stage-availability")
        available = self.recognition(enabled, image) if enabled else None
        if not (available and available.hit):
            key = self.profile["gray_selectors"].get(configured)
            gray = self.recognition(key, image) if key else None
            if gray and gray.hit:
                return Selection(actual, fallback=True)
            raise SweepFailure("stage_availability_unknown_gray_sample_required")
        action = self.profile["stage_selectors"].get(configured)
        if not action:
            raise SweepFailure("configured_stage_not_verified")
        self.action(action)
        selected = self.selected()
        if selected != configured:
            raise SweepFailure("stage_selection_not_confirmed")
        return Selection(selected)

    def open_sweep(self):
        self.require("target_row")
        self.action("blessing_ball")
        self.wait_for("sweep_menu")
        self.click_sweep_menu()
        state = self.outcome(("debug_confirmation", "stamina_title"))
        if state == "stamina_title":
            self.refill_normal_menu("confirmation")
        self.wait_for("debug_confirmation")

    def refill_normal_menu(self, context):
        if not self.refill_service or not self.refill_service.enabled:
            raise SweepFailure("auto_refill_disabled")
        self.require("stamina_title")
        cost = self.read_level_cost(require_level=False)
        if cost.stamina != self.profile["verified_stamina_cost"] or cost.available_stamina >= cost.stamina:
            raise SweepFailure("unexpected_refill_cost_or_stamina")
        before_stage = self.selected()
        self.refill_service.replenish(self.stamina, {"module": "MOD-01-01", "path": context, "stage": before_stage}, cost.stamina)
        if self.selected() != before_stage:
            raise SweepFailure("refill_changed_sweep_context_no_retry")
        image = self.frame("normal-refill-return")
        if context == "result":
            self.require("result", image)
            if self.text("result_reward", image) != self.last_reward:
                raise SweepFailure("refill_result_changed_no_retry")
            return
        if self.recognition("debug_confirmation", image).hit:
            return
        if self.recognition("result", image).hit:
            raise SweepFailure("unexpected_result_after_refill_no_retry")
        if not self.recognition("sweep_menu", image).hit:
            self.require("gym", image)
            self.action("blessing_ball")
            self.wait_for("sweep_menu")
        self.click_sweep_menu()
        self.wait_for("debug_confirmation")

    def prepare_normal_refill(self, context, cost):
        current = self.read_repeat_cost() if context == "result" else self.read_confirmation_cost()
        if current.stamina != cost.stamina or current.available_stamina >= current.stamina:
            raise SweepFailure("stamina_changed_before_refill_trigger")
        self.refill_service.ledger.append("normal_refill_trigger", path=context,
                                          cost=current.stamina, stamina=current.available_stamina)
        self.action("repeat" if context == "result" else "confirm")
        self.wait_for("stamina_title")
        self.refill_normal_menu(context)
        return self.read_repeat_cost() if context == "result" else self.read_confirmation_cost()

    def leave_gym(self):
        self.require("gym")
        self.action("gym_back")
        self.verify_list()

    def click_sweep_menu(self):
        image = self.frame("available-sweep-button")
        self.require("sweep_menu", image)
        for selector, action in (("sweep_available", "sweep"), ("sweep_ticket", "sweep_ticket")):
            if self.recognition(selector, image).hit:
                self.nav.record("sweep_entrance", action=action)
                self.action(action)
                return
        raise SweepFailure("no_recognized_enabled_sweep_button")

    def read_level_cost(self, require_level=True):
        image = self.frame("lv75-cost")
        if require_level:
            self.require("lv75", image)
        cost = re.fullmatch(self.profile["cost_pattern"], self.text("cost", image))
        available = re.fullmatch(self.profile["available_stamina_pattern"], self.text("available_stamina", image))
        if not cost or not available:
            raise SweepFailure("cost_or_available_stamina_unreadable")
        return Cost(int(cost.group(1)), int(available.group(1)), "selected Lv.75 row stamina cost")

    def outcome(self, keys):
        end = time.monotonic() + self.nav.config["state_timeout_seconds"]
        while time.monotonic() < end:
            image = self.frame("sweep-outcome")
            found = [k for k in keys if (r := self.recognition(k, image)) and r.hit]
            if len(found) == 1:
                return found[0]
            if len(found) > 1:
                raise SweepFailure("ambiguous_sweep_outcome")
            time.sleep(self.nav.config["poll_seconds"])
        raise SweepFailure("sweep_outcome_timeout_no_reclick")

    def verify_stage_confirmation(self, stage, image=None):
        image = self.frame("stage-confirmation") if image is None else image
        self.require("debug_confirmation", image)
        modal = self.modal_text(image)
        normalized = re.sub(r"[—－–\s-]", "", modal).replace("！", "!")
        names = [stage, *self.profile.get("confirmation_aliases", {}).get(stage, [])]
        names = [re.sub(r"[—－–\s-]", "", name).replace("！", "!") for name in names]
        if not any(re.fullmatch("是否确认要扫荡【" + re.escape(name) + r"Lv\.75.*[?？]", normalized) for name in names):
            raise SweepFailure("confirmation_stage_or_level_changed")
        if re.search("购买|补充|圣魔晶|道具|不足", modal):
            raise SweepFailure("unconfirmed_extra_resource")
        return modal

    def modal_text(self, image):
        reco = self.recognition("confirmation_text", image)
        if not reco or not reco.hit:
            return ""
        # Native OCR can split a long first line into several boxes and return
        # its right-hand fragment after the second line. Reassemble reading order.
        rows = []
        for item in sorted(reco.raw_detail["filtered"], key=lambda x: (x["box"][1], x["box"][0])):
            y = item["box"][1]
            if not rows or abs(y - rows[-1][0]["box"][1]) > 12:
                rows.append([])
            rows[-1].append(item)
        return "\n".join("".join(x["text"] for x in sorted(row, key=lambda x: x["box"][0])) for row in rows)

    def read_stamina(self, image):
        match = re.fullmatch(self.profile["available_stamina_pattern"], self.text("available_stamina", image))
        if not match:
            raise SweepFailure("stamina_unreadable")
        return int(match.group(1))

    def read_confirmation_cost(self):
        image = self.frame("confirmation-cost")
        self.require("debug_confirmation", image)
        modal = self.verify_stage_confirmation(self.selected(), image)
        value = self.text("cost", image)
        available = self.text("available_stamina", image)
        import re
        cost_match = re.fullmatch(self.profile["cost_pattern"], value)
        available_match = re.fullmatch(self.profile["available_stamina_pattern"], available)
        if not cost_match or not available_match:
            raise SweepFailure("cost_or_available_stamina_unreadable")
        cost = Cost(int(cost_match.group(1)), int(available_match.group(1)), modal)
        self.nav.record("confirmation_cost", stamina=cost.stamina, available_stamina=cost.available_stamina, text=modal)
        return cost

    def read_repeat_cost(self):
        image = self.frame("repeat-cost")
        self.require("result", image)
        import re
        value = self.text("cost", image)
        available = self.text("available_stamina", image)
        cost_match = re.fullmatch(self.profile["cost_pattern"], value)
        available_match = re.fullmatch(self.profile["available_stamina_pattern"], available)
        if not cost_match or not available_match:
            raise SweepFailure("repeat_cost_or_available_stamina_unreadable")
        cost = Cost(int(cost_match.group(1)), int(available_match.group(1)),
                    "verified sweep result with visible Lv75 stamina cost and current stamina")
        self.nav.record("repeat_cost", stamina=cost.stamina, available_stamina=cost.available_stamina)
        return cost

    def confirm_once(self):
        self.verify_stage_confirmation(self.selected())
        self.action("confirm")
        self.wait_for("result")

    def read_result_reward(self):
        self.require("result")
        first = self.text("result_reward")
        second = self.text("result_reward")
        if first != second:
            raise SweepFailure("result_reward_unstable")
        self.last_reward = second
        return second

    def open_repeat(self):
        if self.profile["repeat_path"] not in ("confirmation", "result", "detect") or self.last_reward is None:
            raise SweepFailure("repeat_path_requires_observation_and_implementation")
        self.require("result")
        self.action("repeat")
        end = time.monotonic() + self.nav.config["state_timeout_seconds"]
        while time.monotonic() < end:
            image = self.frame("repeat-outcome")
            confirmation = self.recognition("debug_confirmation", image)
            result = self.recognition("result", image)
            branch = None
            if confirmation and confirmation.hit and not (result and result.hit):
                branch = "confirmation"
            elif result and result.hit and not (confirmation and confirmation.hit):
                if self.text("result_reward", image) != self.last_reward:
                    branch = "result"
            if branch:
                if self.profile["repeat_path"] not in ("detect", branch):
                    raise SweepFailure("repeat_path_changed")
                self.nav.record("repeat_path_observed", state=branch)
                return branch
            time.sleep(self.nav.config["poll_seconds"])
        raise SweepFailure("repeat_outcome_timeout_no_reclick")

    def return_to_list(self):
        for expected, action in self.profile["return_path"]:
            self.require(expected)
            self.action(action)
        self.verify_list()

    def record_progress(self, result):
        self.nav.record("module_progress", **result)

    def stop(self):
        self.nav.stop()
        if self.nav.last_image is not None:
            import cv2
            self.nav.save_failure('module_failure')
