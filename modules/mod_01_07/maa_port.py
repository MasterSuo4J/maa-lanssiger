"""MaaFramework-only list card sampling; unverified interactions remain closed."""
from shared.evidence import capture, reference, checkpoint, protect, keep_recent, derived, evidence_boundary
import hashlib
from shared.provenance import asset_matches
import json
from pathlib import Path
import re
import time
import cv2

from maa.pipeline import JOCR, JTemplateMatch

from navigation import ROOT, lower_card_swipes
from shared.target_contract import confirmation_level
from shared.refill import interrupt_batch_wait_on_refill
from .engine import TempleFailure
from .journal import TempleJournal


PREFIX = "MOD_01_07_"


def validate_profile(profile, mode="check"):
    if profile.get("task_id") != "MOD-01-07":
        raise TempleFailure("profile_task_mismatch")
    for capture in profile.get('captures',[]):
        path=ROOT/capture['path']
        if not asset_matches(ROOT, path, capture['sha256']):
            raise TempleFailure('object_capture_missing_or_changed')
    index_path = ROOT / profile.get("source_index", "")
    if not index_path.is_file():
        raise TempleFailure("source_index_missing")
    index = json.loads(index_path.read_text(encoding="utf8"))
    if index.get("task_id") != "MOD-01-07":
        raise TempleFailure("source_index_task_mismatch")
    for path, digest in ((ROOT / index["capture"], index["capture_sha256"]),
                         (ROOT / "resource/image" / index["template"], index["template_sha256"])):
        if not asset_matches(ROOT, path, digest):
            raise TempleFailure("source_or_template_missing_or_changed")
    if "page_templates" in index:
        source = ROOT / index["entry_capture"]
        if not asset_matches(ROOT, source, index["entry_capture_sha256"]):
            raise TempleFailure("entry_source_missing_or_changed")
        for item in index["page_templates"].values():
            path = ROOT / "resource/image" / item["path"]
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
                raise TempleFailure("page_template_missing_or_changed")
    if "menu_templates" in index:
        source = ROOT / index["menu_capture"]
        if not asset_matches(ROOT, source, index["menu_capture_sha256"]):
            raise TempleFailure("menu_source_missing_or_changed")
        for item in index["menu_templates"].values():
            path = ROOT / "resource/image" / item["path"]
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
                raise TempleFailure("menu_template_missing_or_changed")
    if "confirm_templates" in index:
        source = ROOT / index["confirm_capture"]
        if not asset_matches(ROOT, source, index["confirm_capture_sha256"]):
            raise TempleFailure("confirm_source_missing_or_changed")
        for item in index["confirm_templates"].values():
            path = ROOT / "resource/image" / item["path"]
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
                raise TempleFailure("confirm_template_missing_or_changed")
    if "result_templates" in index:
        source = ROOT / index["result_capture"]
        if not asset_matches(ROOT, source, index["result_capture_sha256"]):
            raise TempleFailure("result_source_missing_or_changed")
        for item in index["result_templates"].values():
            path = ROOT / "resource/image" / item["path"]
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
                raise TempleFailure("result_template_missing_or_changed")
    if profile.get("card_template") != index["template"] or profile.get("card_ready") is not True:
        raise TempleFailure("card_profile_unreviewed")
    if mode in ("preview", "execute") and (
            profile.get("page_ready") is not True or profile.get("return_ready") is not True):
        raise TempleFailure("temple_page_or_return_unreviewed_no_input")
    if mode == "execute" and profile.get("target_mode") != "fixed" and profile.get("sweep_ready") is not True:
        raise TempleFailure("sweep_context_unreviewed_no_input")


def inspect_current_card(nav, profile):
    """Recognize a fully visible card on the current list frame, without input."""
    image = capture(nav, "mod-01-07-list-inspect")
    state = nav.recognize(image)
    if state != "secret":
        return {"state": state, "card": "not_checked"}
    params = JTemplateMatch(template=[profile["card_template"]],
                            roi=tuple(profile["card_roi"]),
                            threshold=[profile["card_threshold"]])
    detail = nav.wait(nav.tasker.post_recognition("TemplateMatch", params, image),
                      PREFIX + "ListCard").get()
    reco = detail.nodes[0].recognition if detail and detail.nodes else None
    found = reco.filtered_results if reco and reco.hit else []
    if len(found) != 1:
        return {"state": state, "card": "missing_or_ambiguous"}
    x, y, w, h = found[0].box
    # The captured card starts 27 px above its title and ends 59 px below it.
    # Keep both edges visible before any future click implementation.
    complete = y >= 77 and y + h + 59 <= 700
    return {"state": state, "card": "complete" if complete else "partial",
            "title_box": [x, y, w, h]}


def _match_one(nav, image, template, roi, threshold, name):
    params = JTemplateMatch(template=[template], roi=roi, threshold=[threshold])
    detail = nav.wait(nav.tasker.post_recognition("TemplateMatch", params, image),
                      PREFIX + name).get()
    reco = detail.nodes[0].recognition if detail and detail.nodes else None
    found = reco.filtered_results if reco and reco.hit else []
    if len(found) != 1:
        raise TempleFailure("recognition_missing_or_ambiguous: " + name)
    return found[0]


def inspect_temple(nav):
    """Two MaaFramework frames; labels are observations, not sweep eligibility."""
    observations = []
    for index in range(2):
        image = capture(nav, f"mod-01-07-temple-{index+1}")
        _match_one(nav, image, "mod_01_07/temple_title.png",
                   (960, 0, 320, 95), 0.92, "PageTitle")
        _match_one(nav, image, "mod_01_07/temple_back.png",
                   (0, 0, 155, 80), 0.95, "PageBack")
        detail = nav.wait(nav.tasker.post_recognition(
            "OCR", JOCR(roi=(235, 0, 520, 50), threshold=0.2), image),
            PREFIX + "TopCounters").get()
        reco = detail.nodes[0].recognition if detail and detail.nodes else None
        found = reco.filtered_results if reco and reco.hit else []
        numbers = [(part.text.strip(), part.box[0]) for part in found
                   if re.fullmatch(r"\d+\s*/\s*\d+", getattr(part, "text", "").strip())]
        daily = [value for value, x in numbers if 390 <= x <= 490]
        challenge = [value for value, x in numbers if 640 <= x <= 740]
        if len(daily) != 1 or len(challenge) != 1:
            raise TempleFailure("top_counters_unreadable_or_ambiguous")
        observations.append({"daily_sweep_display": daily[0],
                             "challenge_display": challenge[0]})
    if observations[0] != observations[1]:
        raise TempleFailure("top_counters_unstable")
    return observations[0]


def inspect_menu(nav, profile=None):
    counters = inspect_temple(nav)
    for index in range(2):
        image = capture(nav, f"mod-01-07-menu-{index+1}")
        for key, roi in (
                ("title", (680, 340, 280, 80)),
                ("orange", (790, 635, 165, 70))):
            template=(profile or {}).get('menu_button_template') if key=='orange' else None
            if key=='orange' and profile:
                roi=tuple(profile.get('menu_button_roi',roi))
            _match_one(nav, image, template or "mod_01_07/menu_" + key + ".png",
                       roi, 0.95, "Menu" + key.capitalize())
    return counters


def inspect_confirmation(nav, profile=None):
    counters = {} if (profile or {}).get('reward_check_mode')=='batch' else inspect_temple(nav)
    if counters and counters["challenge_display"].replace(" ", "") != "1/1":
        raise TempleFailure("confirmation_counters_changed")
    if (profile or {}).get('target_mode') == 'fixed':
        for index in range(2):
            image = capture(nav, f'mod-01-07-confirm-{index+1}')
            _match_one(nav, image, 'mod_01_03/confirmation_corner.png', (345,190,120,90), .95, 'ModalCorner')
            _match_one(nav, image, 'mod_01_07/confirm_button.png', (665,415,160,85), .95, 'ConfirmButton')
            detail = nav.wait(nav.tasker.post_recognition('OCR', JOCR(roi=(380,285,505,95),threshold=.7),image),PREFIX+'Question').get()
            rec = detail.nodes[0].recognition if detail and detail.nodes else None
            hits = rec.filtered_results if rec and rec.hit else []
            text = ''.join(h.text for h in sorted(hits,key=lambda h:(round(h.box[1]/15),h.box[0])))
            _match_one(nav,image,'mod_01_07/confirm_lv70_generic.png',(600,295,270,75),.95,'ConfirmLv70')
            # Native OCR reads this narrow Lv.70 glyph as Lv.7O on two saved
            # frames; the independent level template above must also agree.
            text=text.replace('Lv.7O','Lv.70')
            if not confirmation_level(text, 70):
                raise TempleFailure('confirmation_level_or_action_unverified')
        return counters
    for index in range(2):
        image = capture(nav, f"mod-01-07-confirm-{index+1}")
        for key, roi in (
                ("phrase", (380, 295, 500, 75)),
                ("lv70_generic", (600, 295, 270, 75)),
                ("button", (665, 415, 160, 85))):
            template = (profile or {}).get('confirmation_phrase_template') if key == 'phrase' else None
            _match_one(nav, image, template or "mod_01_07/confirm_" + key + ".png",
                       roi, 0.95, "Confirm" + key.capitalize())
    return counters


def inspect_result(nav, profile=None):
    """Confirm two fresh settlement frames and challenge counter zero."""
    observations = []
    for index in range(2):
        image = capture(nav, f"mod-01-07-result-{index+1}")
        if (profile or {}).get('target_mode') == 'fixed':
            _match_one(nav,image,'mod_01_07/temple_title.png',(960,0,320,95),.92,'ResultTempleTitle')
        for key, roi in (
                ("title", (530, 60, 220, 85)),
                ("cancel", (455, 535, 155, 85)),
                ("repeat", (675, 535, 155, 85)),
                ("zero", (645, 0, 95, 55))):
            _match_one(nav, image, "mod_01_07/result_" + key + ".png",
                       roi, 0.95, "Result" + key.capitalize())
        if (profile or {}).get('reward_check_mode')=='batch':
            observations.append(dict(challenge_display='0/1',stamina_display=None))
            continue
        detail = nav.wait(nav.tasker.post_recognition(
            "OCR", JOCR(roi=(490, 0, 480, 50), threshold=0.2), image),
            PREFIX + "ResultTopCounters").get()
        reco = detail.nodes[0].recognition if detail and detail.nodes else None
        found = reco.filtered_results if reco and reco.hit else []
        numbers = [(part.text.strip(), part.box[0]) for part in found
                   if re.fullmatch(r"\d+\s*/\s*\d+", getattr(part, "text", "").strip())]
        stamina = [value for value, x in numbers if 820 <= x <= 960]
        if len(stamina) != 1:
            raise TempleFailure("result_reward_or_stamina_unreadable")
        observations.append({"challenge_display": "0/1",
                             "stamina_display": stamina[0]})
    if any(item["challenge_display"] != "0/1" for item in observations):
        raise TempleFailure("result_reward_unstable")
    return observations


class MaaTemplePort:
    """Recognize before each input; all device IO is through MaaFramework."""
    def __init__(self, nav, profile, run_id, authorization_id=None):
        self.nav, self.profile, self.run_id = nav, profile, run_id
        self.authorization_id = authorization_id
        self.journal = TempleJournal(ROOT / "runs/mod_01_07/consumption.jsonl")
        self.phase = "unknown"
        self.proof = None

    def read_object(self):
        if self.profile.get('target_mode') == 'fixed':
            inspect_temple(self.nav)
            return 'Lv70扫荡'
        previous,stable=None,0
        allowed={'瓦尔基里','利维艾尔',self.profile.get('actual_stage_pattern','瓦尔基里')}
        for i in range(12):
            image=capture(self.nav, f'temple-object-{i}')
            crop=derived(self.nav, cv2.resize(image[105:153,0:285],(855,144)), image, (0, 105, (285)-(0), (153)-(105)))
            detail=self.nav.wait(self.nav.tasker.post_recognition('OCR',JOCR(roi=(0,0,855,144),threshold=.6),crop),PREFIX+'Object').get()
            rec=detail.nodes[0].recognition if detail and detail.nodes else None
            hits=list(rec.filtered_results) if rec and rec.hit else []
            name=''.join(h.text.strip() for h in sorted(hits,key=lambda h:h.box[0]))
            self.nav.record('temple_object',actual_stage=name,detail=rec.raw_detail if rec else None)
            # The animated dragon can occlude its name. Never accept a prefix;
            # wait for two exact full-name frames within this bounded window.
            stable=stable+1 if name==previous and name in allowed else 1 if name in allowed else 0
            previous=name
            if stable>=2:
                return name
            time.sleep(.3)
        raise TempleFailure('temple_object_unreadable_or_unstable')

    def validate_profile(self, mode):
        validate_profile(self.profile, mode)
        if mode == "execute" and (
                not self.authorization_id or
                self.authorization_id in self.journal.seen_authorizations):
            raise TempleFailure("new_one_sweep_authorization_required")

    def stop(self):
        self.nav.stop()

    def last_evidence(self):
        return self.proof

    def ensure_list(self):
        self.nav.ensure_state("secret")
        self.phase = "secret"

    def locate_card(self):
        self.nav.stable_state("secret")

        def current():
            sample = inspect_current_card(self.nav, self.profile)
            self.proof = reference(self.nav)
            self.nav.record("mod_01_07_card_sample", **sample, evidence=self.proof)
            if sample["state"] != "secret":
                raise TempleFailure("secret_list_unconfirmed")
            return sample["card"] == "complete"

        if current():
            return
        # The temple card remains fully visible at the bottom. A partial
        # or missing card needs only a forward search, never a top reset.
        plan = lower_card_swipes(self.nav, [(650, 565, 650, 245, 500)] * 4)
        for index, swipe in enumerate(plan, 1):
            self.nav.check_stop()
            self.nav.verify_environment()
            self.nav.record("mod_01_07_list_swipe", index=index, points=swipe,
                            evidence=self.proof)
            self.nav.wait(self.nav.controller.post_swipe(*swipe),
                          PREFIX + "ListSwipe")
            time.sleep(0.5)
            self.nav.stable_state("secret")
            if current():
                return
        raise TempleFailure("complete_card_not_found_after_bounded_scroll")

    def click(self, name, template, roi, offset, threshold=0.95):
        if self.nav.offline:
            raise TempleFailure("offline_input_forbidden")
        self.nav.verify_environment()
        node = PREFIX + name + "Click"
        pipeline = {node: {
            "recognition": "TemplateMatch",
            "template": [template], "roi": list(roi), "threshold": [threshold],
            "action": "Click", "target_offset": list(offset),
            "next": [], "post_delay": 800
        }}
        self.nav.record("mod_01_07_input_attempt", action=name,
                        evidence=self.proof)
        job = self.nav.wait(self.nav.tasker.post_task(node, pipeline), node)
        detail = job.get()
        if not detail or not any(item.name == node for item in detail.nodes):
            raise TempleFailure("input_not_completed_no_retry: " + name)

    def hold_menu_button(self, name, template, roi):
        """Open the Windows confirmation with a single press on the stable blessing panel."""
        if self.nav.offline:
            raise TempleFailure("offline_input_forbidden")
        self.nav.verify_environment()
        def button():
            image = capture(self.nav, 'temple-blessing-before-press')
            _match_one(self.nav, image, 'mod_01_07/menu_title.png', (680,340,280,80), .95, 'MenuTitle')
            return tuple(_match_one(self.nav, image, template, roi, .95, name).box)

        first = button()
        time.sleep(self.nav.config['poll_seconds'])
        if first != button():
            raise TempleFailure("temple_menu_moved_before_input")
        x, y, width, height = first
        point = (x + width // 2, y + height // 2)
        self.nav.record('temple_blessing_press', action=name, point=point, hold_ms=150,
                        evidence=reference(self.nav))
        self.nav.check_stop()
        self.nav.wait(self.nav.controller.post_swipe(*point, *point, 150), PREFIX + 'OpenConfirmation')

    def wait_page(self, name, template, roi, threshold=0.95):
        deadline = time.monotonic() + self.nav.config["state_timeout_seconds"]
        stable = 0
        index = 0
        while time.monotonic() < deadline:
            index += 1
            image = capture(self.nav, f"mod-01-07-wait-{name}-{index}")
            try:
                _match_one(self.nav, image, template, roi, threshold, name)
                stable += 1
            except TempleFailure:
                stable = 0
                if name in ("Confirm", "Result"):
                    interrupt_batch_wait_on_refill(self, 7, image)
            if stable >= self.nav.config["stable_samples"]:
                return
            time.sleep(self.nav.config["poll_seconds"])
        raise TempleFailure(name + "_page_timeout")

    def open_card(self):
        self.locate_card()
        self.click("Entry", self.profile["card_template"],
                   self.profile["card_roi"], (80, 20, -160, -40),self.profile['card_threshold'])
        if getattr(self.nav, 'game_window', None) is not None:
            first = inspect_current_card(self.nav, self.profile)
            if first['state'] == 'secret' and first['card'] == 'complete':
                self.nav.verify_environment()
                second = inspect_current_card(self.nav, self.profile)
                if second == first:
                    x, y, width, height = second['title_box']
                    x += width // 2
                    y += height // 2
                    self.nav.record('mod_01_07_entry_retry', title_box=second['title_box'],
                                    point=[x, y], hold_ms=150, evidence=reference(self.nav))
                    self.nav.check_stop()
                    self.nav.wait(self.nav.controller.post_swipe(x, y, x, y, 150),
                                  PREFIX + 'EntryHold')
        self.wait_page("Temple", "mod_01_07/temple_title.png",
                       (960, 0, 320, 95), 0.92)

    def enter_temple(self):
        if self.phase != "secret":
            raise TempleFailure("secret_list_unconfirmed")
        self.open_card()
        inspect_temple(self.nav)
        self.phase = "temple"
        self.proof = reference(self.nav)
        self.actual_stage=self.read_object()
        return self.actual_stage

    def read_reward(self):
        if self.phase == "temple":
            counters = inspect_temple(self.nav)
            self.proof = reference(self.nav)
            challenge = counters["challenge_display"].replace(" ", "")
            if challenge not in ("0/1", "1/1"):
                raise TempleFailure("reward_unreadable_or_out_of_range")
            return int(challenge[0])
        if self.phase == "result":
            inspect_result(self.nav,self.profile)
            self.proof = reference(self.nav)
            return 0
        raise TempleFailure("reward_page_unconfirmed")

    def prepare_sweep(self):
        actual=self.read_object()
        if self.profile.get('target_mode') != 'fixed' and actual != self.profile.get('actual_stage_pattern', '瓦尔基里'):
            raise TempleFailure('temple_object_not_reviewed_no_input')
        if self.phase != "temple" or self.read_reward() != 1:
            raise TempleFailure("sweep_context_unconfirmed")
        image = capture(self.nav, "mod-01-07-before-lv70")
        counters=self.nav.wait(self.nav.tasker.post_recognition('OCR',JOCR(roi=(810,0,155,50),threshold=.2),image),PREFIX+'Stamina').get()
        rec=counters.nodes[0].recognition if counters and counters.nodes else None
        values=[h.text.strip() for h in rec.filtered_results if re.fullmatch(r'\d+/150',h.text.strip())] if rec and rec.hit else []
        if len(values)!=1 or int(values[0].split('/')[0])<20:
            raise TempleFailure('insufficient_or_unreadable_stamina_no_refill')
        self.before_stamina = int(values[0].split('/')[0])
        self.target_row(image)
        self.proof = reference(self.nav)
        self.click("Lv70Blue", "mod_01_07/lv70_blue.png",
                   (950, 505, 85, 85), (18, 18, -36, -36))
        if self.profile.get('target_mode') == 'fixed':
            self.free_menu()
        else:
            inspect_menu(self.nav,self.profile)
        self.phase = "menu"
        self.proof = reference(self.nav)

    def target_row(self, image):
        label = _match_one(self.nav, image, "mod_01_07/lv70_label.png",
                           (590, 505, 240, 85), 0.95, "Lv70Label")
        ball = _match_one(self.nav, image, "mod_01_07/lv70_blue.png",
                          (950, 505, 85, 85), 0.95, "Lv70Blue")
        lx, ly, lw, lh = label.box
        bx, by, bw, bh = ball.box
        if bx <= lx + lw or not ly - 20 <= by + bh // 2 <= ly + lh + 20:
            raise TempleFailure("lv70_blue_row_mismatch")
        if self.profile.get('target_mode') == 'fixed':
            detail=self.nav.wait(self.nav.tasker.post_recognition('OCR',JOCR(roi=(1124,526,48,38),
                threshold=.8,only_rec=True),image),PREFIX+'RowCost').get()
            rec=detail.nodes[0].recognition if detail and detail.nodes else None
            hits=list(rec.filtered_results) if rec and rec.hit else []
            if len(hits)!=1 or hits[0].text.strip()!='20':
                raise TempleFailure('temple_lv70_cost_unverified')
        return ball

    def free_menu(self):
        counters = inspect_temple(self.nav)
        # 07 has no shared-ticket authority. A zero free display must never
        # silently use the historical orange ticket entrance.
        if int(counters['daily_sweep_display'].split('/')[0]) <= 0:
            raise TempleFailure('temple_free_sweeps_exhausted_no_ticket_authority')
        for _ in range(2):
            image = capture(self.nav, 'temple-free-menu')
            _match_one(self.nav,image,'mod_01_07/menu_title.png',(680,340,280,80),.95,'MenuTitle')
            _match_one(self.nav,image,'mod_01_07/menu_blue_leviathan.png',(700,635,210,70),.95,'FreeSweep')

    def reserve(self, before):
        if self.phase != "menu" or before != 1:
            raise TempleFailure("reservation_context_invalid")
        return self.journal.reserve(self.run_id, "sweep_attempt", 1, 1,
                                    self.proof, self.authorization_id,
                                    target_context=dict(target_mode="fixed",level=70,stamina_before=self.before_stamina)
                                    if self.profile.get("target_mode")=="fixed" else None)

    def consume_once(self):
        if self.phase != "menu" or self.journal.pending is None:
            raise TempleFailure("sweep_not_reserved")
        if self.profile.get('target_mode') == 'fixed':
            self.free_menu()
            self.profile = dict(self.profile, menu_button_template='mod_01_07/menu_blue_leviathan.png', menu_button_roi=[700,635,210,70])
        self.click("Sweep", self.profile.get('menu_button_template','mod_01_07/menu_orange.png'),
                   tuple(self.profile.get('menu_button_roi',(790, 635, 165, 70))), (40, 15, -80, -30))
        self.wait_page("Confirm", "mod_01_07/confirm_button.png",
                       (665, 415, 160, 85))
        inspect_confirmation(self.nav,self.profile)
        evidence = str((self.nav.output / "mod-01-07-confirm-2.png").resolve())
        self.journal.mark_confirm_attempt(self.journal.pending, evidence)
        self.proof = evidence
        self.click("Confirm", "mod_01_07/confirm_button.png",
                   (665, 415, 160, 85), (40, 20, -80, -40))
        self.wait_page("Result", "mod_01_07/result_title.png",
                       (530, 60, 220, 85))
        inspect_result(self.nav,self.profile)
        self.phase = "result"
        self.proof = reference(self.nav)

    def commit(self, token, after):
        if self.phase != "result" or after != 0:
            raise TempleFailure("consumption_verification_invalid")
        if self.profile.get('target_mode') == 'fixed':
            observations = inspect_result(self.nav,self.profile)
            stamina = [int(o['stamina_display'].split('/')[0]) for o in observations]
            if stamina[0] != stamina[1] or self.before_stamina - stamina[0] != 20:
                raise TempleFailure('temple_stamina_delta_unverified_no_retry')
            self.proof = dict(result=self.proof, level=70, target_mode='fixed',
                              stamina_before=self.before_stamina, stamina_after=stamina[0], stamina_cost=20)
        self.journal.commit(token, after, self.proof)

    def return_to_list(self):
        if self.phase == "result":
            inspect_result(self.nav,self.profile)
            self.proof = reference(self.nav)
            self.click("ResultCancel", "mod_01_07/result_cancel.png",
                       (455, 535, 155, 85), (40, 15, -80, -30))
            self.wait_page("Temple", "mod_01_07/temple_title.png",
                           (960, 0, 320, 95), 0.92)
            self.phase = "temple"
        if self.phase != "temple":
            raise TempleFailure("return_phase_unconfirmed")
        counters = inspect_temple(self.nav)
        self.proof = reference(self.nav)
        if counters["challenge_display"].replace(" ", "") not in ("0/1", "1/1"):
            raise TempleFailure("return_reward_unreadable")
        self.click("Back", "mod_01_07/temple_back.png",
                   (0, 0, 155, 80), (30, 15, -60, -30))
        self.nav.stable_state("secret")
        self.phase = "secret"

    @evidence_boundary("verify_list")
    def verify_list(self):
        self.nav.stable_state("secret")
        self.phase = "secret"

    def __getattr__(self, name):
        raise TempleFailure("temple_port_method_unimplemented: " + name)
