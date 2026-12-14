"""Module-local adapter over the public Navigator; MaaFramework owns all IO."""
from shared.evidence import capture, reference, checkpoint, protect, keep_recent, derived, evidence_boundary
from shared.provenance import asset_matches
import json
import time

from maa.pipeline import JOCR, JTemplateMatch, JColorMatch
from navigation import ROOT, lower_card_swipes
from .engine import PolarFailure, list_swipes
from .journal import ClaimJournal

PREFIX = "MOD_01_09_"
PROFILE = ROOT / "modules/mod_01_09/profile.json"


def validate_profile(profile, mode="check"):
    if profile.get("task_id") != "MOD-01-09":
        raise PolarFailure("profile_task_mismatch")
    index = json.loads((ROOT / profile["source_index"]).read_text(encoding="utf8"))
    if index.get("task_id") != "MOD-01-09":
        raise PolarFailure("source_index_task_mismatch")
    for item in index["assets"]:
        for key in ("source", "template"):
            path = ROOT / item[key]
            if not asset_matches(ROOT, path, item[key + "_sha256"]):
                raise PolarFailure("source_or_template_missing_or_changed")
    if mode != "check" and (not profile.get("card_ready") or not profile.get("page_ready")):
        raise PolarFailure("page_profile_unreviewed_no_device_input")
    return index


def ocr(nav, image, roi, label):
    detail = nav.wait(nav.tasker.post_recognition("OCR", JOCR(
        roi=tuple(roi), threshold=0.2), image), PREFIX + label).get()
    rec = detail.nodes[0].recognition if detail and detail.nodes else None
    return [dict(text=getattr(hit, "text", "").strip(), box=list(hit.box))
            for hit in (rec.filtered_results if rec and rec.hit else [])]


def matches(nav, image, spec, label):
    detail = nav.wait(nav.tasker.post_recognition("TemplateMatch", JTemplateMatch(
        template=[spec["template"]], roi=tuple(spec["roi"]),
        threshold=[spec.get("threshold", 0.95)]), image), PREFIX + label).get()
    rec = detail.nodes[0].recognition if detail and detail.nodes else None
    return list(rec.filtered_results if rec and rec.hit else [])


def card_box(nav, image):
    spec = dict(template="mod_01_09/card_title.png", roi=[350, 70, 370, 600], threshold=0.93)
    found = matches(nav, image, spec, "Card")
    labels = [row for row in ocr(nav, image, (350, 70, 370, 600), "CardOCR")
              if row["text"] == "极星的国度"]
    if len(found) > 1 or len(labels) > 1:
        raise PolarFailure("card_ambiguous")
    if len(found) != 1 or len(labels) != 1:
        return None
    x, y, w, h = found[0].box
    ox, oy, ow, oh = labels[0]["box"]
    if not (x <= ox + ow / 2 <= x + w and y <= oy + oh / 2 <= y + h):
        raise PolarFailure("card_ocr_template_disagree")
    return tuple(found[0].box)


def find_card(nav):
    nav.stable_state("secret")
    swipes = lower_card_swipes(nav, list_swipes())
    for index in range(len(swipes) + 1):
        image = capture(nav, f"list-{index}")
        box = card_box(nav, image)
        if box:
            nav.record("polar_card", box=box, swipe_pixels=sum(
                item[1] - item[3] for item in swipes[:index]))
            return box
        if index == len(swipes):
            break
        nav.verify_environment()
        nav.record("polar_list_swipe", segment=index + 1, gesture=swipes[index],
                   cumulative_pixels=sum(item[1] - item[3] for item in swipes[:index+1]))
        nav.wait(nav.controller.post_swipe(*swipes[index]), PREFIX + "ListSwipe")
        time.sleep(0.6)
        nav.stable_state("secret")
    raise PolarFailure("card_missing_after_1000px_no_retry")


def enter_sample(nav):
    box = find_card(nav)
    # A fresh exact card recognition immediately precedes input.
    nav.stable_state("secret")
    box = card_box(nav, capture(nav, "before-enter"))
    if box is None:
        raise PolarFailure("card_changed_before_input")
    x, y, w, h = box
    nav.verify_environment()
    nav.wait(nav.controller.post_click(x + w // 2, y + h // 2), PREFIX + "EnterCard")
    time.sleep(1.0)
    return capture(nav, "after-enter")


class MaaPolarPort:
    def __init__(self, nav, profile, run_id, from_page=False):
        self.nav, self.profile, self.run_id = nav, profile, run_id
        self.evidence = []
        self.serial = 0
        self.journal = ClaimJournal(ROOT / "runs/mod_01_09/claims.jsonl")
        self.reservation = None
        self.from_page = from_page
        self.claim_input_attempts = 0

    def capture(self, label):
        self.serial += 1
        name = f"{self.serial:03d}-{label}"
        image = capture(self.nav, name)
        keep_recent(self.evidence, reference(self.nav, image))
        return image

    def preflight(self, mode):
        validate_profile(self.profile, mode)

    def ensure_list(self):
        if self.from_page:
            self.verify_page()
            return
        self.nav.ensure_state("secret")

    def enter_card(self):
        if self.from_page:
            return
        try:
            enter_sample(self.nav)
        finally:
            self.evidence.extend(str(path.resolve()) for path in sorted(self.nav.output.glob("*.png"))
                                 if str(path.resolve()) not in self.evidence)

    def page_on(self, image):
        anchors = self.profile["page_anchors"]
        if len(anchors) != 2 or any(len(matches(self.nav, image, spec, "PageAnchor")) != 1
                                    for spec in anchors):
            raise PolarFailure("polar_page_unverified_no_input")

    def verify_page(self):
        self.page_on(self.capture("page"))

    def gray_on(self, image):
        spec = self.profile.get("gray_button")
        if not self.profile.get("gray_ready") or not spec:
            return False
        if len(matches(self.nav, image, spec, "GrayButton")) != 1:
            return False
        # Actual sampled interior is achromatic; a blue template with similar
        # luminance must never be treated as gray by normalized correlation.
        detail = self.nav.wait(self.nav.tasker.post_recognition("ColorMatch", JColorMatch(
            lower=[[0, 0, 0]], upper=[[179, 25, 255]], method=40,
            roi=(1174, 604, 75, 85), count=6000, connected=False), image),
            PREFIX + "GrayColor").get()
        rec = detail.nodes[0].recognition if detail and detail.nodes else None
        return bool(rec and rec.hit)

    def button_on(self, image):
        self.page_on(image)
        gray = self.gray_on(image)
        active = self.profile.get("available_button")
        blue = bool(self.profile.get("available_ready") and active
                    and len(matches(self.nav, image, active, "AvailableButton")) == 1)
        if gray == blue:
            return "unknown"
        return "gray" if gray else "available"

    @evidence_boundary("read_button")
    def read_button(self):
        states = [self.button_on(self.capture("button-1")),
                  self.button_on(self.capture("button-2"))]
        if states[0] != states[1]:
            raise PolarFailure("claim_button_unstable_no_input")
        self.nav.record("polar_button", state=states[0], samples=2)
        return states[0]

    def reserve_claim(self):
        if self.read_button() != "available":
            raise PolarFailure("available_button_changed_no_input")
        self.reservation = self.journal.reserve(self.run_id, list(self.evidence))
        return self.reservation

    def claim_once(self, token):
        if token is not self.reservation:
            raise PolarFailure("claim_reservation_required")
        if self.read_button() != "available":
            raise PolarFailure("available_button_changed_after_reservation")
        image = self.capture("immediate-before-claim")
        if self.button_on(image) != "available":
            raise PolarFailure("claim_context_changed_no_input")
        found = matches(self.nav, image, self.profile["available_button"], "ClaimTarget")
        if len(found) != 1:
            raise PolarFailure("claim_target_ambiguous")
        x, y, w, h = found[0].box
        self.nav.verify_environment()
        checkpoint(self.nav, 'before_claim')
        self.nav.record("claim_input_attempt", task="MOD-01-09", reservation=token)
        self.claim_input_attempts += 1
        self.nav.wait(self.nav.controller.post_click(x + w // 2, y + h // 2), PREFIX + "ClaimOnce")

    def capture_after_claim(self):
        time.sleep(0.8)
        self.capture("after-claim")

    def success_ready(self):
        return self.profile.get("success_ready") is True

    def verify_claim_success(self, token):
        if token is not self.reservation or self.read_button() != "gray":
            raise PolarFailure("blue_to_gray_unverified_no_retry")
        self.journal.settle(token, list(self.evidence))

    def return_ready(self):
        return self.profile.get("return_ready") is True

    def return_to_list(self):
        image = self.capture("before-return")
        self.page_on(image)
        found = matches(self.nav, image, self.profile["page_anchors"][1], "ReturnTarget")
        if len(found) != 1:
            raise PolarFailure("return_target_unverified_no_input")
        x, y, w, h = found[0].box
        self.nav.verify_environment()
        self.nav.wait(self.nav.controller.post_click(x + w // 2, y + h // 2), PREFIX + "Return")
        self.nav.stable_state("secret")

    @evidence_boundary("verify_list")
    def verify_list(self):
        self.nav.stable_state("secret")
        self.capture("final-secret")

    def stop(self):
        self.nav.stop()
