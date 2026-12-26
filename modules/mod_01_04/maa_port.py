"""MaaFramework-only recognition and input for MOD-01-04."""
from shared.evidence import capture, reference, checkpoint, protect, keep_recent, derived, evidence_boundary
from shared.provenance import asset_matches
import re
import time
from shared.refill import interrupt_batch_wait_on_refill

import cv2
from maa.pipeline import JOCR, JTemplateMatch

from framework_runtime import TARGET_DISPLAY
from navigation import ROOT
from runner.clients import is_windows_client
from .engine import TreasureFailure, parse_reward

PREFIX = "MOD_01_04_"


def valid_roi(value):
    return (isinstance(value, (list, tuple)) and len(value) == 4
            and all(type(v) is int for v in value)
            and value[0] >= 0 and value[1] >= 0
            and value[2] > 0 and value[3] > 0
            and value[0] + value[2] <= 1280 and value[1] + value[3] <= 720)


def reviewed_templates(spec):
    names = spec.get("template")
    names = [names] if isinstance(names, str) else names
    return (isinstance(names, list) and bool(names)
            and all(isinstance(name, str)
                    and re.fullmatch(r"mod_01_04/[a-z0-9_]+\.png", name)
                    and (ROOT / "resource/image" / name).is_file()
                    for name in names))


def validate_profile(profile, consuming=False):
    if (profile.get("task_id") != "MOD-01-04"
            or profile.get("verified_environment") != TARGET_DISPLAY
            or profile.get("preview_ready") is not True):
        raise TreasureFailure("treasure_real_ui_profile_required")
    captures = profile.get("captures")
    if not isinstance(captures, list) or not captures:
        raise TreasureFailure("treasure_real_captures_required")
    for capture in captures:
        path = ROOT / capture.get("path", "")
        if (not re.fullmatch(r"[0-9a-f]{64}", capture.get("sha256", ""))
                or not asset_matches(ROOT, path, capture["sha256"])):
            raise TreasureFailure("capture_missing_or_changed")
    if type(profile.get("reward_max")) is not int or profile["reward_max"] < 1:
        raise TreasureFailure("reward_range_unreviewed")
    if type(profile.get("card_reference_y")) is not int or not 0 <= profile["card_reference_y"] < 720:
        raise TreasureFailure("card_reference_unreviewed")
    scroll, reset = profile.get("scroll"), profile.get("reset_scroll")
    def valid_swipe(value, down):
        return (isinstance(value, list) and len(value) == 5
                and all(type(v) is int for v in value)
                and all(0 <= value[i] < (1280 if i % 2 == 0 else 720) for i in range(4))
                and ((value[1] < value[3]) if down else (value[1] > value[3]))
                and 100 <= value[4] <= 2000)
    if (not valid_swipe(scroll, False) or not valid_swipe(reset, True)
            or type(profile.get("reset_swipes")) is not int or not 1 <= profile["reset_swipes"] <= 3
            or type(profile.get("max_scrolls")) is not int or not 1 <= profile["max_scrolls"] <= 6):
        raise TreasureFailure("scroll_not_reviewed")
    selectors = {"card", "key_icon", "list_reward", "list_reward_digit", "list_zero", "treasure", "treasure_reward"}
    actions = {"enter", "back"}
    if consuming:
        if not (profile.get("consume_ready") is True or profile.get('single_sweep_ready') is True) or profile.get("result_path") != "dismiss_then_back":
            raise TreasureFailure("consumption_ui_unverified")
        selectors |= {"result", "result_reward", "network_abnormal"}
        actions |= {"sweep", "repeat", "dismiss_result"}
    for key in selectors:
        spec = profile.get("selectors", {}).get(key, {})
        if spec.get("recognition") not in ("OCR", "TemplateMatch") or not valid_roi(spec.get("roi")):
            raise TreasureFailure("selector_not_reviewed: " + key)
        if spec["recognition"] == "TemplateMatch" and not reviewed_templates(spec):
            raise TreasureFailure("template_missing: " + key)
    for key in actions:
        spec = profile.get("actions", {}).get(key, {})
        if (spec.get("recognition") != "TemplateMatch" or spec.get("action") != "Click"
                or not valid_roi(spec.get("roi"))):
            raise TreasureFailure("action_not_reviewed: " + key)
        if not reviewed_templates(spec):
            raise TreasureFailure("action_template_missing: " + key)
    if consuming:
        exits = profile.get("exit_paths", {})
        if exits.get("result") != ["dismiss_result", "back"]:
            raise TreasureFailure("result_exit_unreviewed")


class MaaTreasurePort:
    def __init__(self, nav, profile, stopped, journal=None):
        self.nav, self.profile, self.stopped, self.journal = nav, profile, stopped, journal
        self.phase, self.sequence, self.proof = "unknown", 0, None

    def guard(self):
        if self.stopped.is_set():
            raise KeyboardInterrupt()
        self.nav.check_stop()

    def frame(self, label):
        self.guard()
        self.sequence += 1
        stem = f"{self.sequence:03d}-{label}"
        image = capture(self.nav, stem)
        self.proof = reference(self.nav, image)
        return image

    def one(self, key, image, roi=None, *, selector=None):
        self.guard()
        original = image
        spec = dict(self.profile["selectors"][key] if selector is None else selector)
        kind = spec.pop("recognition")
        scale = spec.pop("scale", 1)
        if roi is not None:
            if not valid_roi(roi):
                raise TreasureFailure("shifted_roi_invalid: " + key)
            spec["roi"] = roi
        if scale != 1:
            if kind != "OCR" or type(scale) is not int or not 2 <= scale <= 4:
                raise TreasureFailure("selector_scale_invalid: " + key)
            x, y, w, h = spec["roi"]
            image = derived(self.nav, cv2.resize(image[y:y + h, x:x + w], (w * scale, h * scale)), image, (x, y, (x + w)-(x), (y + h)-(y)))
            spec["roi"] = (0, 0, w * scale, h * scale)
        params = JOCR(**spec) if kind == "OCR" else JTemplateMatch(**spec)
        detail = self.nav.wait(self.nav.tasker.post_recognition(kind, params, image), PREFIX + key).get()
        reco = detail.nodes[0].recognition if detail and detail.nodes else None
        self.nav.record("treasure_recognition", selector=key, detail=reco.raw_detail if reco else None)
        hits = list(reco.filtered_results) if reco and reco.hit else []
        if (key == 'treasure_reward' and selector is None and not hits and reco
                and is_windows_client(self.nav) and scale == 3
                and not any(r.get('text', '').strip() for r in reco.raw_detail.get('all', []))):
            # The narrow key count can disappear at 3x on PC. Re-read the
            # same pixels at the settlement scale. Never override a digit,
            # resolve conflicting hits, or substitute the list's old count.
            return self.one(key, original, roi, selector=dict(self.profile['selectors'][key], scale=4))
        if key in ('key_icon', 'list_zero') and len(hits) > 1:
            # Different crops of the same icon or digit may share a center.
            # Keep distinct candidates ambiguous.
            centers = [(h.box[0]+h.box[2]/2, h.box[1]+h.box[3]/2) for h in hits]
            if all(abs(x-centers[0][0]) <= 4 and abs(y-centers[0][1]) <= 4 for x,y in centers):
                hits = hits[:1]
        if len(hits) != 1:
            raise TreasureFailure("recognition_missing_or_ambiguous: " + key)
        return hits[0]

    def text(self, key, image):
        text = getattr(self.one(key, image), "text", None)
        if not isinstance(text, str) or not text.strip():
            raise TreasureFailure("ocr_text_missing: " + key)
        return text.strip()

    def card_roi(self, key, card):
        base = self.profile["selectors"][key]["roi"]
        dy = card.box[1] - self.profile["card_reference_y"]
        return [base[0], base[1] + dy, base[2], base[3]]

    def action(self, key):
        self.guard()
        if self.nav.offline:
            raise TreasureFailure("offline_input_forbidden")
        self.nav.verify_environment()
        entry, click = PREFIX + key + "_Entry", PREFIX + key + "_Click"
        delay = 0 if is_windows_client(self.nav) and key == "enter" else 800
        pipeline = {entry: dict(next=[click], timeout=3000, pre_delay=0, post_delay=0),
                    click: dict(**self.profile["actions"][key], next=[], pre_delay=0, post_delay=delay)}
        self.nav.record("treasure_action", action=key, evidence=self.proof)
        detail = self.nav.wait(self.nav.tasker.post_task(entry, pipeline), click).get()
        if not detail or not any(node.name == click for node in detail.nodes):
            raise TreasureFailure("action_not_completed: " + key)

    def wait_page(self, key):
        end = time.monotonic() + self.nav.config["state_timeout_seconds"]
        stable = 0
        while time.monotonic() < end:
            image = self.frame("wait-" + key)
            if key == "result" and "network_abnormal" in self.profile.get("selectors", {}):
                try:
                    self.one("network_abnormal", image)
                except TreasureFailure:
                    pass
                else:
                    raise TreasureFailure("network_abnormal_pending_review_no_retry")
            try:
                self.one(key, image)
                stable += 1
            except TreasureFailure:
                stable = 0
                if key == "result":
                    interrupt_batch_wait_on_refill(self, 4, image)
            if stable >= self.nav.config["stable_samples"]:
                self.phase = key
                return
            time.sleep(self.nav.config["poll_seconds"])
        raise TreasureFailure("page_timeout: " + key)

    def wait_result_gone(self):
        end = time.monotonic() + self.nav.config["state_timeout_seconds"]
        stable = 0
        while time.monotonic() < end:
            image = self.frame("wait-result-gone")
            try:
                self.one("result", image)
            except TreasureFailure:
                self.one("treasure", image)
                stable += 1
            else:
                stable = 0
            if stable >= self.nav.config["stable_samples"]:
                self.phase = "treasure"
                return
            time.sleep(self.nav.config["poll_seconds"])
        raise TreasureFailure("result_not_dismissed")

    def validate_rules(self, consuming):
        validate_profile(self.profile, consuming)
        if consuming:
            if self.journal is None:
                raise TreasureFailure("persistent_journal_required")
            self.journal.require_reconciled()

    def ensure_list(self):
        self.nav.ensure_state("secret")
        self.phase = "secret"

    def locate_card(self):
        self.nav.stable_state("secret")
        def inspect():
            image = self.frame("list-card")
            try:
                card = self.one("card", image)
            except TreasureFailure:
                return False
            key = self.one("key_icon", image, self.card_roi("key_icon", card))
            if key.box[0] <= card.box[0] or key.box[1] <= card.box[1]:
                raise TreasureFailure("key_not_on_target_card")
            self.read_list_reward(image, card, key)
            self.phase = "secret"
            return True

        if inspect():
            return
        if self.nav.offline:
            raise TreasureFailure("offline_scroll_forbidden")
        # Reset to the known top area, then advance through the list in small
        # bounded steps. The larger exploratory swipe crossed the target.
        plan = self.nav.card_search_swipes(self.profile["reset_scroll"], self.profile["reset_swipes"],
                                           self.profile["scroll"], self.profile["max_scrolls"])
        for attempt, swipe in enumerate(plan, 1):
            self.nav.verify_environment()
            self.nav.record("treasure_scroll", attempt=attempt, points=swipe, evidence=self.proof)
            self.nav.wait(self.nav.controller.post_swipe(*swipe), "treasure_scroll")
            time.sleep(1.0)
            self.nav.stable_state("secret")
            if inspect():
                return
        raise TreasureFailure("complete_card_not_found_after_bounded_scroll")

    @evidence_boundary("verify_list")
    def verify_list(self):
        self.nav.stable_state("secret")

    @evidence_boundary("list_reward")
    def list_reward(self):
        self.locate_card()
        values = []
        for _ in range(2):
            image = self.frame("list-reward")
            card = self.one("card", image)
            key = self.one("key_icon", image, self.card_roi("key_icon", card))
            values.append(self.read_list_reward(image, card, key))
        if values[0] != values[1]:
            raise TreasureFailure("list_reward_unstable")
        return values[0]

    def read_list_reward(self, image, card, key=None):
        # The sampled label and low-confidence single digit are separate OCR
        # results. Require both in the same ROI, with the number to the right.
        spec = self.profile["selectors"]["list_reward"]
        x, y, w, h = self.card_roi("list_reward", card)
        if not valid_roi((x, y, w, h)):
            raise TreasureFailure("shifted_reward_roi_invalid")
        scale = spec.get("scale", 1)
        if type(scale) is not int or not 2 <= scale <= 4:
            raise TreasureFailure("list_reward_scale_invalid")
        cropped = derived(self.nav, cv2.resize(image[y:y + h, x:x + w], (w * scale, h * scale)), image, (x, y, (x + w)-(x), (y + h)-(y)))
        params = JOCR(roi=(0, 0, w * scale, h * scale), threshold=spec["threshold"])
        detail = self.nav.wait(self.nav.tasker.post_recognition("OCR", params, cropped),
                               PREFIX + "list_reward").get()
        reco = detail.nodes[0].recognition if detail and detail.nodes else None
        self.nav.record("treasure_recognition", selector="list_reward",
                        detail=reco.raw_detail if reco else None)
        found = reco.filtered_results if reco and reco.hit else []
        labels = [part for part in found if getattr(part, "text", "").strip() == "挑战次数"]
        aliases = self.profile.get("list_reward_aliases", {})
        digits = [part for part in found
                  if re.fullmatch(r"\d+", getattr(part, "text", "").strip())
                  or getattr(part, "text", "").strip() in aliases]
        if digits and is_windows_client(self.nav):
            # PC OCR can read the key's teeth as a second number. Only exclude
            # boxes wholly inside this frame's key and left of the count field.
            if key is None:
                key = self.one("key_icon", image, self.card_roi("key_icon", card))
            kx, ky, kw, kh = key.box
            right = min(kx + kw, self.card_roi("list_reward_digit", card)[0])

            def on_key(part):
                dx, dy, dw, dh = part.box
                return (kx <= x + dx / scale and x + (dx + dw) / scale <= right
                        and ky <= y + dy / scale and y + (dy + dh) / scale <= ky + kh)

            digits = [part for part in digits if not on_key(part)]
        if len(labels) != 1 or len(digits) > 1:
            raise TreasureFailure("list_reward_unreadable_or_ambiguous")
        try:
            self.one("list_zero", image, self.card_roi("list_zero", card))
            zero = True
        except TreasureFailure:
            zero = False
        if not digits:
            if zero:
                return 0
            # Detection can omit the narrow glyph "1" beside the key icon.
            # Recognize only that same frame's number field, after the label
            # was found. This is an independent reading, not a conversion of
            # an unrecognized character such as "D" into an assumed number.
            digit_roi = self.card_roi("list_reward_digit", card)
            label_right = x + (labels[0].box[0] + labels[0].box[2]) / scale
            if digit_roi[0] <= label_right:
                raise TreasureFailure("list_reward_position_invalid")
            digit = self.one("list_reward_digit", image, digit_roi)
        else:
            digit = digits[0]
            if digit.box[0] <= labels[0].box[0] + labels[0].box[2]:
                raise TreasureFailure("list_reward_position_invalid")
        value = digit.text.strip()
        parsed = parse_reward(str(aliases.get(value, value)), self.profile["reward_max"])
        if zero and parsed != 0:
            raise TreasureFailure("list_reward_ocr_template_disagree")
        return parsed

    def enter_treasure(self):
        self.locate_card()
        self.action("enter")
        self.wait_page("treasure")
        self.one("treasure", self.frame("entered-treasure"))
        return "逃跑的宝藏"

    def sweep_enabled(self, image):
        self.one('treasure', image)
        action = self.profile['actions']['sweep']
        selector = {k: action[k] for k in ('recognition', 'template', 'roi', 'threshold')}
        try:
            self.one('sweep_enabled', image, selector=selector)
            return True
        except TreasureFailure:
            self.one('sweep_disabled', image)
            return False

    def prepare_direct_sweep(self, expected_keys, refill):
        """The treasure button becomes disabled before any shortage dialog appears."""
        from shared.refill import CommonStaminaUI
        from shared.stamina import RefillError, StaminaService

        if self.sweep_enabled(self.frame('before-direct-sweep')):
            return
        if expected_keys <= 0 or self.snapshot('treasure') != expected_keys:
            raise TreasureFailure('treasure_keys_changed_before_refill')
        ui = CommonStaminaUI(self.nav, 4, inventory_only=True, module_profile=self.profile)
        if ui.read_stamina() >= 20:
            raise TreasureFailure('treasure_sweep_disabled_with_sufficient_stamina')
        if refill is None or not refill.enabled:
            raise RefillError('insufficient_stamina_no_refill')
        ui.open()
        try:
            StaminaService(refill.journal, True).replenish(ui.menu, {
                'task_id': 'MOD-01-04', 'stage': '逃跑的宝藏',
                'path': 'disabled_sweep_low_stamina', 'keys_before': expected_keys,
            }, 20, 1, requested=True)
        except RefillError as error:
            if str(error) in ('hamburger_inventory_empty', 'hamburger_daily_limit_reached'):
                ui.menu.close_stamina_menu()
            raise
        if self.snapshot('treasure') != expected_keys:
            raise TreasureFailure('treasure_keys_changed_during_refill')
        if not self.sweep_enabled(self.frame('after-direct-sweep-refill')):
            raise TreasureFailure('treasure_sweep_still_disabled_after_refill')

    @evidence_boundary("snapshot")
    def snapshot(self, phase):
        values = []
        for _ in range(2):
            image = self.frame(phase + "-state")
            self.one(phase, image)
            text = self.text(phase + "_reward", image)
            text = str(self.profile.get("reward_aliases", {}).get(text, text))
            values.append(parse_reward(text, self.profile["reward_max"]))
        if values[0] != values[1]:
            raise TreasureFailure("counters_unstable")
        self.phase = phase
        return values[0]

    def verify_input_context(self, previous, repeated):
        if repeated and self.profile.get('repeat_ready') is not True:
            raise TreasureFailure('repeat_path_unreviewed_no_input')
        phase = "result" if repeated else "treasure"
        if self.phase != phase or self.snapshot(phase) != previous:
            raise TreasureFailure("input_context_changed_no_retry")

    def reserve(self, current):
        if self.journal is None:
            raise TreasureFailure("persistent_journal_required")
        return self.journal.reserve(current, self.proof)

    def consume_once(self, repeated):
        self.action("repeat" if repeated else "sweep")
        self.wait_page("result")

    def commit(self, token, after):
        proof = self.proof
        self.journal.commit(token, after, proof)
        return proof

    def return_to_list(self):
        if self.phase == "result":
            self.action("dismiss_result")
            self.wait_result_gone()
        if self.phase != "treasure":
            raise TreasureFailure("exit_phase_unknown")
        self.action("back")
        self.nav.stable_state("secret")
        self.phase = "secret"

    def stop(self):
        self.nav.stop()
