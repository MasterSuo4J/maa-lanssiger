"""MOD-01-05 MaaFramework recognition, navigation and non-consuming input."""
from shared.evidence import capture, reference, checkpoint, protect, keep_recent, derived, evidence_boundary
from shared.provenance import asset_matches
import re
import time

import cv2
from maa.pipeline import JOCR, JTemplateMatch

from framework_runtime import TARGET_DISPLAY
from navigation import ROOT
from .engine import BondFailure, parse_reward


PREFIX = "MOD_01_05_"


def validate_profile(profile, consuming=False):
    if profile.get("task_id") != "MOD-01-05" or profile.get("verified_environment") != TARGET_DISPLAY:
        raise BondFailure("profile_environment_unreviewed")
    if profile.get("preview_ready") is not True:
        raise BondFailure("preview_profile_unreviewed")
    captures = profile.get("captures")
    if not isinstance(captures, list) or len(captures) < 2:
        raise BondFailure("captures_missing")
    for capture in captures:
        path = ROOT / capture.get("path", "")
        digest = capture.get("sha256", "")
        if not re.fullmatch(r"[0-9a-f]{64}", digest) or not asset_matches(ROOT, path, digest):
            raise BondFailure("capture_missing_or_changed")
    required = ("card", "reward_label", "land", "back", "lv70_label", "lv70_ball",
                "lv70_cost20", "menu", "sweep", "confirm_lv70", "confirm_corner",
                "confirm_button", "result", "dismiss_result", "repeat_button", "result_zero")
    for key in required:
        name = profile.get("templates", {}).get(key)
        if (not isinstance(name, str) or not re.fullmatch(r"mod_01_05/[a-z0-9_]+\.png", name)
                or not (ROOT / "resource/image" / name).is_file()):
            raise BondFailure("template_missing: " + key)
    for key in ("scroll_up", "scroll_down"):
        swipe = profile.get(key)
        if (not isinstance(swipe, list) or len(swipe) != 5
                or not all(type(v) is int for v in swipe)
                or not all(0 <= swipe[i] < (1280 if i % 2 == 0 else 720) for i in range(4))
                or not 100 <= swipe[4] <= 2000):
            raise BondFailure("scroll_unreviewed")
    if (profile["scroll_up"][1] <= profile["scroll_up"][3]
            or profile["scroll_down"][1] >= profile["scroll_down"][3]
            or type(profile.get("reset_swipes")) is not int
            or not 1 <= profile["reset_swipes"] <= 3
            or type(profile.get("max_search_swipes")) is not int
            or not 1 <= profile["max_search_swipes"] <= 6):
        raise BondFailure("scroll_unreviewed")
    if consuming and not (profile.get('consume_ready') is True or profile.get('single_sweep_ready') is True):
        raise BondFailure('consumption_path_unreviewed_no_input')
    if profile.get('ticket_menu_ready'):
        evidence=profile.get('ticket_capture',{})
        for path,digest in [(ROOT/evidence.get('path',''),evidence.get('sha256')),
                            (ROOT/'resource/image'/evidence.get('template',''),evidence.get('template_sha256'))]:
            if not digest or not asset_matches(ROOT, path, digest):
                raise BondFailure('ticket_capture_or_template_missing_or_changed')


class MaaBondPort:
    def __init__(self, nav, profile, stopped, journal=None, ticket_budget=None):
        self.nav, self.profile, self.stopped = nav, profile, stopped
        self.phase, self.sequence, self.proof = "unknown", 0, None
        self.journal, self.reserved = journal, None
        from shared.maa_tickets import TicketMenu
        self.ticket_menu=TicketMenu(nav,profile['templates']['menu'])
        self.ticket_before=None
        from shared.tickets import TicketBudget
        self.ticket_budget=ticket_budget if ticket_budget is not None else TicketBudget(0)
        self.ticket_token=None

    def validate_execution(self, limit):
        validate_profile(self.profile, consuming=True)
        if self.journal is None:
            raise BondFailure('persistent_journal_required')
        self.journal.require_reconciled()
        if limit > 1 and self.profile.get('repeat_ready') is not True:
            raise BondFailure('repeat_path_unreviewed_no_input')

    def prepare(self, reward, repeated):
        if repeated:
            if self.profile.get('repeat_ready') is not True:
                raise BondFailure('repeat_path_unreviewed_no_input')
            context = self.result_context()
            self.match('lv70_cost20', self.frame('repeat-cost'), (1030,505,150,75))
            context['cost'] = 20
        else:
            self.open_menu()
            self.action('sweep')
            context = self.wait_context(self.confirm_context, 'confirmation')
        if context['reward'] != reward:
            raise BondFailure('pre_input_reward_changed')
        return context

    def wait_context(self, reader, label, previous=None):
        end = time.monotonic() + self.nav.config['state_timeout_seconds']
        while time.monotonic() < end:
            self.guard()
            try:
                context = reader()
                if previous is None or context['reward'] != previous['reward']:
                    return context
            except BondFailure:
                pass
            time.sleep(self.nav.config['poll_seconds'])
        raise BondFailure(label + '_timeout_no_retry')

    def reserve(self, before):
        if 'tickets' in before:
            self.ticket_token=self.ticket_budget.reserve('MOD-01-05',self.proof)
        self.reserved = dict(before)
        return self.journal.reserve(before, self.proof)

    def consume_once(self, before, repeated):
        current = self.result_context() if repeated else self.confirm_context()
        if current['reward'] != before['reward'] or current['stamina'] != before['stamina'] or self.reserved != before:
            raise BondFailure('reserved_context_changed_no_input')
        self.action('repeat' if repeated else 'confirm')

    def new_result(self, before):
        return self.wait_context(self.result_context, 'new_result', before)

    def commit(self, token, after):
        if self.result_context() != after:
            raise BondFailure('settlement_changed_no_retry')
        proof=self.proof;observed=dict(after)
        if self.reserved and 'tickets' in self.reserved:
            self.action('dismiss_result');self.wait_result_gone();self.open_menu()
            observed['tickets']=self.ticket_menu.stock()
            proof=dict(result=proof,tickets=self.ticket_menu.proof)
        self.journal.commit(token, observed, proof)
        if self.reserved and 'tickets' in self.reserved:
            self.ticket_budget.commit(self.ticket_token,proof)
        self.reserved = None

    def guard(self):
        if self.stopped.is_set():
            raise KeyboardInterrupt("user_stopped")
        self.nav.check_stop()

    def frame(self, label):
        self.guard()
        self.sequence += 1
        stem = f"{self.sequence:03d}-{label}"
        image = capture(self.nav, stem)
        self.proof = reference(self.nav, image)
        return image

    def recognize(self, name, image, kind, params):
        self.guard()
        detail = self.nav.wait(self.nav.tasker.post_recognition(kind, params, image),
                               PREFIX + name).get()
        reco = detail.nodes[0].recognition if detail and detail.nodes else None
        self.nav.record("bond_recognition", selector=name,
                        detail=reco.raw_detail if reco else None, evidence=self.proof)
        return reco.filtered_results if reco and reco.hit else []

    def match(self, key, image, roi, threshold=0.95):
        found = self.recognize(key, image, "TemplateMatch", JTemplateMatch(
            template=[self.profile["templates"][key]], roi=roi, threshold=[threshold]))
        if len(found) != 1:
            raise BondFailure("recognition_missing_or_ambiguous: " + key)
        return found[0]

    def reward(self, image, roi, name, label=None):
        if name == "list_reward":
            x, y, w, h = roi
            image = derived(self.nav, cv2.resize(image[y:y + h, x:x + w], (w * 3, h * 3)), image, (x, y, (x + w)-(x), (y + h)-(y)))
            found = self.recognize(name, image, "OCR", JOCR(
                roi=(0, 0, w * 3, h * 3), threshold=0.2))
        elif name in ('land_reward','result_reward'):
            # The adjacent plus icon is otherwise read as an extra zero: 0/10.
            labels=self.recognize(name+'_label',image,'OCR',JOCR(roi=(500,0,140,52),threshold=.8,expected=['每日奖励']))
            if len(labels)!=1:
                raise BondFailure('reward_label_unreadable_or_ambiguous')
            crop=derived(self.nav, cv2.resize(image[0:50,640:713],(219,150)), image, (640, 0, (713)-(640), (50)-(0)))
            found=self.recognize(name,crop,'OCR',JOCR(roi=(0,0,219,150),threshold=.8))
        else:
            found = self.recognize(name, image, "OCR", JOCR(roi=roi, threshold=0.2))
        numbers = [part for part in found if re.fullmatch(
            r"\d+\s*/\s*\d+", getattr(part, "text", "").strip())]
        if len(numbers) != 1:
            raise BondFailure("reward_unreadable_or_ambiguous")
        if label is not None and (numbers[0].box[0] / 3 + roi[0]
                                  <= label.box[0] + label.box[2]):
            raise BondFailure("reward_not_right_of_label")
        try:
            return parse_reward(numbers[0].text.strip())[0]
        except BondFailure:
            if name == "result_reward":
                self.match("result_zero", image, (640, 0, 90, 52))
                return 0
            raise

    def card(self, image):
        card = self.match("card", image, (325, 50, 645, 630), 0.90)
        y = card.box[1]
        if not 75 <= y <= 540 or y + 136 > 690:
            raise BondFailure("card_not_complete")
        label = self.match("reward_label", image, (815, y + 96, 150, 42), 0.90)
        if not y + 100 <= label.box[1] <= y + 140:
            raise BondFailure("reward_not_on_target_card")
        current = self.reward(image, (815, y + 96, 150, 42), "list_reward", label)
        return current

    def ensure_list(self):
        self.nav.ensure_state("secret")
        self.phase = "secret"

    def locate_card(self):
        self.nav.stable_state("secret")

        def inspect():
            image = self.frame("list-card")
            try:
                self.match("card", image, (325, 50, 645, 630), 0.90)
            except BondFailure:
                return False
            try:
                self.card(image)
            except BondFailure as error:
                if str(error) == "card_not_complete":
                    return False
                raise
            return True

        if inspect():
            return
        if self.nav.offline:
            raise BondFailure("offline_scroll_forbidden")
        plan = self.nav.card_search_swipes(self.profile["scroll_down"], self.profile["reset_swipes"],
                                           self.profile["scroll_up"], self.profile["max_search_swipes"])
        for index, swipe in enumerate(plan, 1):
            self.guard()
            self.nav.verify_environment()
            self.nav.record("bond_scroll", index=index, points=swipe, evidence=self.proof)
            self.nav.wait(self.nav.controller.post_swipe(*swipe), "bond_scroll")
            time.sleep(0.5)
            self.nav.stable_state("secret")
            if inspect():
                return
        raise BondFailure("complete_card_not_found_after_bounded_scroll")

    @evidence_boundary("list_reward")
    def list_reward(self):
        self.locate_card()
        values = [self.card(self.frame("list-reward")) for _ in range(2)]
        if values[0] != values[1]:
            raise BondFailure("list_reward_unstable")
        return values[0]

    @evidence_boundary("verify_list")
    def verify_list(self):
        self.nav.stable_state("secret")
        self.phase = "secret"

    def action(self, key):
        self.guard()
        if self.nav.offline:
            raise BondFailure("offline_input_forbidden")
        self.nav.verify_environment()
        if key=='sweep' and self.ticket_before is not None:
            self.ticket_budget.require_available('MOD-01-05')
            if self.ticket_menu.stock()!=self.ticket_before:
                raise BondFailure('ticket_stock_changed_before_input')
            self.ticket_menu.click();return
        if key == "enter":
            template, roi, threshold = "card", [325, 50, 645, 630], 0.90
        elif key == "back":
            template, roi, threshold = "back", [0, 0, 155, 80], 0.95
        elif key == "ball":
            template, roi, threshold = "lv70_ball", [980, 505, 70, 80], 0.95
        elif key == "sweep":
            template, roi, threshold = "sweep", [700, 625, 230, 80], 0.95
        elif key == "confirm":
            template, roi, threshold = "confirm_button", [645, 405, 200, 105], 0.95
        elif key == "dismiss_result":
            template, roi, threshold = "dismiss_result", [435, 520, 200, 110], 0.95
        elif key == 'repeat':
            template, roi, threshold = 'repeat_button', [650,520,200,110], 0.95
        else:
            raise BondFailure("action_unreviewed")
        entry, click = PREFIX + key + "_Entry", PREFIX + key + "_Click"
        pipeline = {entry: {"next": [click], "timeout": 3000, "pre_delay": 0, "post_delay": 0},
                    click: {"recognition": "TemplateMatch",
                            "template": [self.profile["templates"][template]],
                            "roi": roi, "threshold": [threshold], "action": "Click",
                            "target_offset": [8, 8, -16, -16] if key == "ball" else
                                             [12, 8, -24, -16],
                            "next": [], "post_delay": 800}}
        self.nav.record("bond_action", action=key, evidence=self.proof)
        detail = self.nav.wait(self.nav.tasker.post_task(entry, pipeline), click).get()
        if not detail or not any(node.name == click for node in detail.nodes):
            raise BondFailure("action_not_completed: " + key)

    def wait_land(self):
        end = time.monotonic() + self.nav.config["state_timeout_seconds"]
        stable = 0
        while time.monotonic() < end:
            image = self.frame("wait-land")
            try:
                self.match("land", image, (1000, 0, 280, 95))
                stable += 1
            except BondFailure:
                stable = 0
            if stable >= self.nav.config["stable_samples"]:
                self.phase = "land"
                return
            time.sleep(self.nav.config["poll_seconds"])
        raise BondFailure("land_page_timeout")

    def enter_land(self):
        self.locate_card()
        self.action("enter")
        self.wait_land()

    def land_reward(self):
        if self.phase != "land":
            raise BondFailure("land_page_unconfirmed")
        values = []
        for _ in range(2):
            image = self.frame("land-reward")
            self.match("land", image, (1000, 0, 280, 95))
            values.append(self.reward(image, (500, 0, 225, 52), "land_reward"))
        if values[0] != values[1]:
            raise BondFailure("land_reward_unstable")
        return values[0]

    def stamina(self, image):
        found = self.recognize("stamina", image, "OCR", JOCR(roi=(813, 0, 135, 53), threshold=0.2))
        values = [part.text.strip() for part in found
                  if re.fullmatch(r"\d+\s*/\s*\d+", getattr(part, "text", "").strip())]
        if len(values) != 1:
            raise BondFailure("stamina_unreadable_or_ambiguous")
        current, maximum = map(int, re.split(r"\s*/\s*", values[0]))
        if current < 0 or maximum != 150:
            raise BondFailure("stamina_invalid")
        return current

    def target(self, image):
        self.match("land", image, (1000, 0, 280, 95))
        row = self.match("lv70_label", image, (600, 500, 235, 90))
        ball = self.match("lv70_ball", image, (980, 505, 70, 80))
        self.match("lv70_cost20", image, (1030, 505, 150, 75))
        bx, by, bw, bh = ball.box
        rx, ry, rw, rh = row.box
        if bx <= rx + rw or not ry <= by + bh // 2 <= ry + rh:
            raise BondFailure("lv70_ball_row_mismatch")
        return dict(reward=self.reward(image, (500, 0, 225, 52), "land_reward"),
                    stamina=self.stamina(image), cost=20)

    def menu_context(self):
        values = []
        for _ in range(2):
            image = self.frame("menu-context")
            self.match("land", image, (1000, 0, 280, 95))
            self.match("menu", image, (695, 325, 290, 105))
            try:
                self.match("sweep", image, (700, 625, 230, 80));self.ticket_before=None
            except BondFailure:
                if self.profile.get('ticket_menu_ready') is not True:raise
                self.ticket_budget.require_available('MOD-01-05')
                self.ticket_menu.orange(image);self.ticket_before=self.ticket_menu.stock()
                if self.ticket_before<1:raise BondFailure('sweep_ticket_inventory_empty')
            self.match("lv70_cost20", image, (1030, 505, 150, 75))
            values.append(dict(reward=self.reward(image, (500, 0, 225, 52), "land_reward"),
                               stamina=self.stamina(image), cost=20))
        if values[0] != values[1]:
            raise BondFailure("menu_context_unstable")
        self.phase = "menu"
        return values[0]

    def open_menu(self):
        if self.phase != "land":
            raise BondFailure("land_page_unconfirmed")
        before = self.target(self.frame("pre-ball"))
        self.action("ball")
        end = time.monotonic() + self.nav.config["state_timeout_seconds"]
        while time.monotonic() < end:
            try:
                after = self.menu_context()
            except BondFailure:
                time.sleep(self.nav.config["poll_seconds"])
                continue
            if after != before:
                raise BondFailure("target_and_menu_context_disagree")
            return after
        raise BondFailure("menu_timeout")

    @evidence_boundary("confirm_context")
    def confirm_context(self):
        values = []
        for _ in range(2):
            image = self.frame("confirm-context")
            self.match("land", image, (1000, 0, 280, 95))
            self.match("confirm_corner", image, (330, 175, 100, 110))
            # Daily target names change the horizontal position of Lv.70.
            self.match("confirm_lv70", image, (555, 305, 310, 80))
            self.match("confirm_button", image, (645, 405, 200, 105))
            self.match("lv70_cost20", image, (1030, 505, 150, 75))
            values.append(dict(reward=self.reward(image, (500, 0, 225, 52), "land_reward"),
                               stamina=self.stamina(image), cost=20))
        if values[0] != values[1]:
            raise BondFailure("confirmation_context_unstable")
        self.phase = "confirm"
        result=values[0]
        if self.ticket_before is not None:result=dict(result,tickets=self.ticket_before)
        return result

    @evidence_boundary("result_context")
    def result_context(self):
        values = []
        for _ in range(2):
            image = self.frame("result-context")
            self.match("land", image, (1000, 0, 280, 95))
            self.match("result", image, (500, 55, 260, 100))
            self.match("dismiss_result", image, (435, 520, 200, 110))
            self.match("repeat_button", image, (650, 520, 200, 110))
            values.append(dict(reward=self.reward(image, (500, 0, 225, 52), "result_reward"),
                               stamina=self.stamina(image)))
        if values[0] != values[1]:
            raise BondFailure("result_context_unstable")
        self.phase = "result"
        return values[0]

    def wait_result_gone(self):
        end = time.monotonic() + self.nav.config["state_timeout_seconds"]
        stable = 0
        while time.monotonic() < end:
            image = self.frame("wait-result-gone")
            try:
                self.match("land", image, (1000, 0, 280, 95))
                try:
                    self.match("result", image, (500, 55, 260, 100))
                except BondFailure:
                    stable += 1
                else:
                    stable = 0
            except BondFailure:
                stable = 0
            if stable >= self.nav.config["stable_samples"]:
                self.phase = "land"
                return
            time.sleep(self.nav.config["poll_seconds"])
        raise BondFailure("result_not_dismissed")

    def return_to_list(self):
        if self.phase=='menu':
            self.match('menu',self.frame('before-ticket-menu-close'),(695,325,290,105))
            self.nav.wait(self.nav.controller.post_press_key(4),'CloseBondTicketMenu');self.wait_land()
        if self.phase == "result":
            self.action("dismiss_result")
            self.wait_result_gone()
        if self.phase != "land":
            raise BondFailure("exit_phase_unknown")
        image = self.frame("pre-back")
        self.match("land", image, (1000, 0, 280, 95))
        self.match("back", image, (0, 0, 155, 80))
        self.action("back")
        self.nav.stable_state("secret")
        self.phase = "secret"
