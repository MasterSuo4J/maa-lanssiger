"""All screen recognition and device input run through MaaFramework."""
import hashlib
import json
import time
from pathlib import Path

from maa.pipeline import JOCR, JTemplateMatch
from runner.clients import is_windows_client
from .engine import FateError, ordered_boxes, parse_free_count


SETTLEMENT_TITLE_ROI = (500, 75, 280, 110)


def validate_profile(profile, root):
    if profile.get("task_id") != "MOD-07" or profile.get("operation") != "fate_sweep":
        raise FateError("fate_profile_mismatch")
    index = json.loads((Path(root)/"modules/mod_07/assets.json").read_text(encoding="utf8"))
    for asset in index["assets"]:
        path = Path(root)/asset["path"]
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != asset["sha256"]:
            raise FateError("fate_asset_missing_or_changed:"+asset["name"])
    for spec in profile["templates"].values():
        if not (Path(root)/"resource/image"/spec["template"]).is_file():
            raise FateError("fate_template_missing")
    return index


class MaaFatePort:
    def __init__(self, nav, profile, refill=None):
        self.nav, self.p = nav, profile
        self.refill = refill
        self._stamina_ui = None
        self.last = None

    def check_stop(self):
        self.nav.check_stop()

    def record(self, event, **data):
        # Queue per-row events are retained, without any cross-run execution lock.
        from runner.storage import append_event
        append_event(self.nav.output/"fate-events.jsonl", event, **data)
        self.nav.record("fate_"+event, **data)
        if event in ("sweep_input_attempt", "free_count", "finished"):
            self.nav.evidence_store.checkpoint("MOD07:"+event, count=1)
        elif event == "settlement_seen":
            self.nav.evidence_store.persist(self.nav.evidence_store.latest,
                "MOD07:settlement_seen", roi=(230, 85, 820, 550))
        elif event == "stamina_required":
            self.nav.evidence_store.persist(self.nav.evidence_store.latest,
                "MOD07:stamina_required", roi=(260, 85, 840, 525))
        elif event in ("recovering", "stamina_refill_failed"):
            # Freeze the actual problem before return_main changes the page.
            self.nav.evidence_store.checkpoint("MOD07:recovering", count=1, full=True)

    def capture(self, label):
        self.last = self.nav.capture("MOD07-"+label)
        return self.last

    def hits(self, image, name, roi=None):
        spec = self.p["templates"][name]
        region = tuple(roi or spec["roi"])
        threshold = spec["threshold"]
        if "android_threshold" in spec and not is_windows_client(self.nav):
            # On LD14 a spent sword after re-entry scored up to 0.901356.
            # Use the same threshold for the list and the final target check.
            threshold = spec["android_threshold"]
        if "method" in spec:
            detail = self.nav.wait(self.nav.tasker.post_recognition(
                "TemplateMatch", JTemplateMatch(template=[spec["template"]],
                    roi=region, threshold=[threshold],
                    method=spec["method"]), image), "MOD07-"+name).get()
            reco = detail.nodes[0].recognition if detail and detail.nodes else None
            return [tuple(h.box) for h in reco.filtered_results] if reco and reco.hit else []
        return [tuple(h.box) for h in self.nav.template_hits(
            image, spec["template"], region, threshold)]

    def ocr(self, image, roi):
        detail = self.nav.wait(self.nav.tasker.post_recognition(
            "OCR", JOCR(roi=tuple(roi), threshold=.3), image), "MOD07-OCR").get()
        reco = detail.nodes[0].recognition if detail and detail.nodes else None
        return [(h.text, tuple(h.box)) for h in (reco.filtered_results if reco and reco.hit else [])]

    def click(self, box, label):
        self.check_stop()
        x, y, w, h = box
        if not (0 <= x < x+w <= 1280 and 0 <= y < y+h <= 720):
            raise FateError("invalid_click_box")
        self.nav.wait(self.nav.controller.post_click(x+w//2, y+h//2), "MOD07-"+label)
        # Each of these transitions immediately polls a fresh frame for a
        # different tab, selection, menu or outcome before another input.
        if not (is_windows_client(self.nav) and label in (
                "enter", "fragments", "open-menu", "check", "sweep")):
            self.pause(.6)

    def pause(self, seconds):
        end = time.monotonic()+seconds
        while time.monotonic() < end:
            self.check_stop()
            time.sleep(min(.05, max(0, end-time.monotonic())))

    def wait_for(self, label, probe):
        end = time.monotonic()+self.p["wait_seconds"]
        while time.monotonic() < end:
            self.check_stop()
            found = probe(self.capture(label))
            if found:
                return found
            self.pause(self.p["poll_seconds"])
        raise FateError(label+"_timeout")

    def one(self, image, name):
        hits = self.hits(image, name)
        return hits[0] if len(hits) == 1 else None

    def is_menu(self, image):
        return bool(self.one(image, "counter_title"))

    def is_list(self, image):
        return not self.is_menu(image) and bool(self.one(image, "fragments_active"))

    def return_main(self):
        # This method also handles dimmed back buttons under the sweep menu.
        # Click one recognized button, then inspect the resulting page again.
        for _ in range(self.p["max_back_clicks"]+1):
            def main_or_back(image):
                # Home anchors remain visible under the stamina dialog. Close
                # that verified overlay before accepting the underlying home.
                ui = self.stamina_ui()
                if ui.stamina_menu_visible(image):
                    return ("back", tuple(ui.require("stamina_close", image).box))
                state = self.nav.recognize(image)
                if state in ("home", "world"):
                    return (state, None)
                if state == "secret":
                    # The daily list's back has different surrounding artwork
                    # from the Fate menu. Reuse the verified navigation asset
                    # only when the list's own anchors identify this page.
                    spec = self.nav.pipeline["ClickSecretBack"]
                    hits = self.nav.template_hits(image, spec["template"],
                                                  spec["roi"], spec["threshold"])
                    box = tuple(hits[0].box) if len(hits) == 1 else None
                else:
                    box = self.one(image, "back")
                return ("back", box) if box else None
            state, box = self.wait_for("return-main", main_or_back)
            if state in ("home", "world"):
                self.record("main_verified", state=state)
                return state
            if _ == self.p["max_back_clicks"]:
                break
            self.click(box, "back")
            if not is_windows_client(self.nav):
                self.pause(.6)
        raise FateError("return_main_no_progress")

    def enter_list(self):
        image = self.capture("before-entry")
        state = self.nav.recognize(image)
        if state not in ("home", "world"):
            raise FateError("main_changed_before_entry")
        box = self.one(image, "entry_world" if state == "world" else "entry")
        if box is None:
            raise FateError("entry_icon_missing")
        self.click(box, "enter")
        # The side panel animates horizontally; require stable tab coordinates.
        previous = None
        def tab(image):
            nonlocal previous
            if self.is_menu(image):
                return None
            active = self.one(image, "fragments_active")
            box = active or self.one(image, "fragments_inactive")
            current = (bool(active), box) if box else None
            stable = current is not None and current == previous
            previous = current
            return current if stable else None
        active, box = self.wait_for("fragment-tab", tab)
        if not active:
            self.click(box, "fragments")
        self.wait_for("fragment-list", self.is_list)

    def targets_on(self, image, include_gray=False):
        boxes = self.hits(image, "sword_gold")
        if include_gray:
            boxes += self.hits(image, "sword_gray")
        return ordered_boxes(boxes)

    def list_targets(self, include_gray=False):
        def targets(image):
            if not self.is_list(image):
                return None
            # An observed list with no gold icons is a valid result. The
            # caller may open a gray menu read-only to inspect today's count.
            return (self.targets_on(image, include_gray),)
        return self.wait_for("sword-list", targets)[0]

    def open_menu(self, box, read_only=False):
        # Re-match the icon immediately before input; don't use a stale portrait.
        # A just-completed gray icon cannot qualify for another sweep menu.
        if is_windows_client(self.nav):
            # The selection rule accepts only top-left positions within 15px
            # of the original icon. Scan the area that contains every candidate.
            x, y, w, h = box
            bounds = self.p['templates']['sword_gold']['roi']
            left, top = max(bounds[0], x-15), max(bounds[1], y-15)
            right = min(bounds[0]+bounds[2], x+w+15)
            bottom = min(bounds[1]+bounds[3], y+h+15)
            region = (left, top, right-left, bottom-top)
            def nearby(image):
                if not self.is_list(image):
                    return None
                matches = self.hits(image, 'sword_gold', region)
                if read_only:
                    matches += self.hits(image, 'sword_gray', region)
                if len(matches) != 1:
                    matches = self.targets_on(image, read_only)
                return (matches,)
            fresh = self.wait_for('sword-list', nearby)[0]
        else:
            fresh = self.list_targets(include_gray=read_only)
        candidates = [b for b in fresh if abs(b[0]-box[0]) < 15 and abs(b[1]-box[1]) < 15]
        if len(candidates) != 1:
            raise FateError("target_position_changed")
        self.click(candidates[0], "open-menu")
        self.wait_for("sweep-menu", self.is_menu)

    def read_free(self):
        def counter(image):
            if not self.is_menu(image):
                return None
            values = []
            for text, _ in self.ocr(image, self.p["count_roi"]):
                try:
                    values.append(parse_free_count(text))
                except FateError:
                    pass
            return (values[0],) if len(values)==1 else None
        first = self.wait_for("free-count", counter)[0]
        second = self.wait_for("free-count-confirm", counter)[0]
        if first != second:
            raise FateError("free_count_unstable")
        return first

    def checkbox_state(self, image):
        if not self.is_menu(image):
            raise FateError("menu_changed")
        checked = ordered_boxes(self.hits(image,"checked"))
        unchecked = ordered_boxes(self.hits(image,"unchecked"))
        if any(abs(a[1]-b[1])<25 for a in checked for b in unchecked):
            raise FateError("checkbox_ambiguous")
        return checked, unchecked

    def select_all(self):
        for _ in range(8):
            checked, unchecked = self.checkbox_state(self.capture("checkboxes"))
            if not checked and not unchecked:
                raise FateError("checkboxes_not_found")
            if not unchecked:
                return
            box = unchecked[0]
            self.click(box, "check")
            def became_checked(image):
                if not self.is_menu(image):
                    return None
                return any(abs(b[1]-box[1])<25 for b in self.hits(image,"checked"))
            self.wait_for("checkbox-selected", became_checked)
        raise FateError("checkbox_selection_no_progress")

    def result_prompt(self, image, *, quick_probe=False, full_fallback=True):
        # A modal settlement may leave the fragment tab visible behind it.
        # The observed Fate settlement has no "click to continue" text. Its
        # unique title establishes the foreground in this sweep-result flow.
        if self.is_menu(image):
            return None
        if quick_probe:
            if is_windows_client(self.nav):
                boxes = self.nav.template_hits(image, "mod_01_01/result_title.png", SETTLEMENT_TITLE_ROI, .96)
                if len(boxes) == 1:
                    return tuple(boxes[0].box)
            titles = self.result_title_boxes(self.ocr(image, SETTLEMENT_TITLE_ROI))
            if titles:
                return titles[0] if len(titles) == 1 else None
            if not full_fallback:
                return None
        # A moved title is still valid. Before dismissal the entire fresh
        # frame must contain exactly one title, including outside the usual ROI.
        titles = self.result_title_boxes(self.ocr(image, [0,0,1280,720]))
        if len(titles) != 1:
            return None
        # Title recognition establishes the foreground, not a dismiss button.
        return titles[0]

    def result_title_boxes(self, rows):
        return [box for text,box in rows
                if text.replace(" ","") in self.p["result_titles"]]

    def sweep(self, before_input):
        # Re-read the actual free counter immediately before consumption.
        if self.read_free() == 0:
            raise FateError("free_count_became_zero")
        image = self.capture("before-sweep")
        checked, unchecked = self.checkbox_state(image)
        if not checked or unchecked:
            raise FateError("checkboxes_changed")
        box = self.one(image,"sweep")
        if box is None:
            raise FateError("active_sweep_button_missing")
        before_input()
        self.click(box,"sweep")
        if is_windows_client(self.nav):
            # On the first transition frame the panel often has not appeared.
            # On the next fresh observation the full-screen fallback is eligible.
            first = True
            def outcome(image):
                nonlocal first
                current = self.sweep_outcome(image, full_fallback=not first)
                first = False
                return current
            self.wait_for("settlement",outcome)
        else:
            self.wait_for("settlement",self.sweep_outcome)

    def stamina_ui(self):
        if self._stamina_ui is None:
            from .refill import FateStaminaUI
            self._stamina_ui = FateStaminaUI(self)
        return self._stamina_ui

    def sweep_outcome(self, image, *, full_fallback=True):
        if self.stamina_ui().stamina_menu_visible(image):
            raise FateError("stamina_required")
        return self.result_prompt(image, quick_probe=True, full_fallback=full_fallback)

    def refill_stamina(self):
        from shared.stamina import StaminaService, RefillError
        ui = self.stamina_ui()
        ui.menu.require_menu(ui.frame("fate-blocked-sweep"))
        if self.refill is None or not self.refill.enabled:
            try:
                ui.menu.close_stamina_menu()
            except Exception as error:
                self.record("stamina_close_failed", reason=str(error),
                            original="insufficient_stamina_no_refill")
            raise FateError("insufficient_stamina_no_refill")
        try:
            StaminaService(self.refill.journal, True).replenish(ui.menu,
                dict(task_id="MOD-07", path="observed_hamburger_menu"),
                0, 1, requested=True)
        except RefillError as error:
            if str(error) in ("hamburger_inventory_empty", "hamburger_daily_limit_reached"):
                try:
                    ui.menu.close_stamina_menu()
                except Exception as close_error:
                    self.record("stamina_close_failed", reason=str(close_error), original=str(error))
            raise
        self.record("hamburger_replenished", quantity=1)

    def close_result(self):
        self.wait_for("settlement-close",self.result_prompt)
        # Live 2026-11-06: the panel title absorbs taps. The sampled area
        # outside its left edge closes it; only click after fresh recognition.
        self.click(self.p["result_dismiss_box"],"dismiss-result")
        def closed(image):
            if is_windows_client(self.nav):
                if not self.is_list(image):
                    return False
                return not self.result_title_boxes(self.ocr(image, [0,0,1280,720]))
            titles = self.result_title_boxes(self.ocr(image, [0,0,1280,720]))
            # The background fragment tab alone does not prove dismissal.
            return self.is_list(image) and not titles
        self.wait_for("list-after-result",closed)
        self.record("settlement_closed")
