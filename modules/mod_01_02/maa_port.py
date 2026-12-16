"""Task-local MaaFramework adapter; uses the public Navigator and device lease."""
from shared.evidence import capture, reference, checkpoint, protect, keep_recent, derived, evidence_boundary, read_color_image
import hashlib
from shared.provenance import asset_matches
import json
import os
import tempfile
from pathlib import Path
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import cv2

from maa.pipeline import JOCR, JTemplateMatch
from framework_runtime import TARGET_DISPLAY
from navigation import ROOT
from runner.clients import is_windows_client
from shared.target_contract import confirmation_level
from shared.refill import interrupt_batch_wait_on_refill
from .engine import TARGET, Snapshot, TrainingFailure, fraction

PREFIX = "MOD_01_02_"


class Journal:
    """Persistent task journal: unknown consumption survives a process restart."""
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.rows = []
        if self.path.exists():
            self.rows = [json.loads(line) for line in self.path.read_text(encoding="utf8").splitlines()]
        for index, row in enumerate(self.rows):
            if row.get("id") != index or row.get("event") not in ("reserve", "verified"):
                raise TrainingFailure("consumption_journal_invalid")
        verified = [r["reservation"] for r in self.rows if r["event"] == "verified"]
        reserved = [r["id"] for r in self.rows if r["event"] == "reserve"]
        if len(set(verified)) != len(verified) or any(r not in reserved for r in verified):
            raise TrainingFailure("consumption_journal_invalid")

    def require_reconciled(self):
        verified = {r["reservation"] for r in self.rows if r["event"] == "verified"}
        return [r for r in self.rows if r['event']=='reserve' and r['id'] not in verified]

    def append(self, event, **data):
        data = protect(data)
        row = dict(id=len(self.rows), event=event,
                   time=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(), **data)
        with self.path.open("ab", buffering=0) as stream:
            raw = (json.dumps(row, ensure_ascii=False) + "\n").encode()
            if stream.write(raw) != len(raw):
                raise TrainingFailure("consumption_journal_short_write")
            os.fsync(stream.fileno())
        self.rows.append(row)
        return row["id"]


class MaaTrainingPort:
    def __init__(self, nav, profile, stopped, journal=None):
        self.nav, self.profile, self.stopped = nav, profile, stopped
        self.journal = journal
        self.sequence = 0
        self.target_confirmed = False
        self.reserved_state = None
        self.reward_total = profile.get("reward_total")
        self._entry_reward = None
        self._layout_pending = False

    def guard(self):
        if self.stopped.is_set():
            raise KeyboardInterrupt("user_stopped")
        self.nav.check_stop()

    def frame(self, label):
        self.guard()
        self.sequence += 1
        image = capture(self.nav, f"{self.sequence:03d}-{label}")
        self.proof = reference(self.nav, image)
        return image

    def recognition(self, key, image):
        spec = self.profile["selectors"][key]
        kind = spec["recognition"]
        params = {k: v for k, v in spec.items() if k != "recognition"}
        scale = params.pop('scale', 1)
        if scale != 1:
            if kind != 'OCR' or type(scale) is not int or not 2 <= scale <= 4:
                raise TrainingFailure('ocr_scale_unreviewed')
            x,y,w,h = params['roi']
            image = derived(self.nav, cv2.resize(image[y:y+h,x:x+w],(w*scale,h*scale)), image, (x, y, (x + w)-(x), (y + h)-(y)))
            params['roi'] = (0,0,w*scale,h*scale)
        if kind == "OCR":
            params = JOCR(**params)
        elif kind == "TemplateMatch":
            params = JTemplateMatch(**params)
        else:
            raise TrainingFailure("unsupported_framework_recognition")
        detail = self.nav.wait(self.nav.tasker.post_recognition(kind, params, image), PREFIX + key).get()
        reco = detail.nodes[0].recognition if detail and detail.nodes else None
        self.nav.record("module_recognition", task=PREFIX, selector=key,
                        hit=bool(reco and reco.hit), detail=reco.raw_detail if reco else None)
        return reco

    def one(self, key, image):
        reco = self.recognition(key, image)
        if not reco or not reco.hit or len(reco.filtered_results) != 1:
            raise TrainingFailure("recognition_missing_or_ambiguous: " + key)
        return reco.filtered_results[0]

    def text(self, key, image):
        text = getattr(self.one(key, image), "text", None)
        if not isinstance(text, str) or not text.strip():
            raise TrainingFailure("ocr_text_missing: " + key)
        return text.strip()

    def has(self, key, image):
        reco = self.recognition(key, image)
        return bool(reco and reco.hit)

    def action(self, key):
        self.guard()
        if self.nav.offline:
            raise TrainingFailure("offline_input_forbidden")
        self.nav.verify_environment()
        spec = self.profile["actions"].get(key)
        if not spec or spec.get("recognition") != "TemplateMatch" or spec.get("action") != "Click":
            raise TrainingFailure("action_not_reviewed: " + key)
        entry, click = PREFIX + key + "_Entry", PREFIX + key + "_Click"
        # Each transition has a distinct destination with stable-sample recognition.
        delay = 0 if is_windows_client(self.nav) and key in ("enter_training", "target_ball", "sweep") else 800
        pipeline = {entry: dict(next=[click], timeout=3000, pre_delay=0, post_delay=0),
                    click: dict(**spec, next=[], pre_delay=0, post_delay=delay)}
        self.nav.record("module_action_started", task=PREFIX, action=key)
        self.guard()
        detail = self.nav.wait(self.nav.tasker.post_task(entry, pipeline), click).get()
        self.nav.record("module_action_finished", task=PREFIX, action=key,
                        nodes=[n.name for n in detail.nodes] if detail else [])

    def wait_for(self, key, *, entry=None):
        start = time.monotonic()
        end = start + self.nav.config["state_timeout_seconds"]
        unchanged = 0
        retried = False
        stable = 0
        while time.monotonic() < end:
            self.guard()
            image = self.frame("wait-" + key)
            reco = self.recognition(key, image)
            stable = stable + 1 if reco and reco.hit and len(reco.filtered_results) == 1 else 0
            if stable >= self.nav.config["stable_samples"]:
                return image
            if key == "training" and entry is not None:
                # Only a continuous, unchanged source page permits one entry hold.
                # Any transition (including an unknown frame) disarms it for good.
                if (reco and reco.hit) or not self._same_entry(image, entry):
                    entry = None
                else:
                    unchanged += 1
                    elapsed = time.monotonic() - start
                    if unchanged >= max(2, self.nav.config["stable_samples"]) and elapsed >= (2 if retried else .8):
                        if retried:
                            raise TrainingFailure("training_entry_unchanged")
                        if time.monotonic() >= end or not self._hold_entry(entry, end):
                            entry = None
                        retried = True
                        unchanged = 0
                        start = time.monotonic()
            if stable == 0 and key in ("confirmation", "result"):
                interrupt_batch_wait_on_refill(self, 2, image)
            time.sleep(self.nav.config["poll_seconds"])
        raise TrainingFailure("page_timeout: " + key)

    def _same_entry(self, image, entry):
        box, reward = entry
        if self.nav.recognize(image) != "secret":
            return False
        try:
            return (tuple(self.one("training_card", image).box) == box
                    and self.reward(self.text("list_reward", image)) == reward)
        except TrainingFailure:
            return False

    def _hold_entry(self, entry, end):
        if self.nav.offline:
            raise TrainingFailure("offline_input_forbidden")
        self.nav.verify_environment()
        image = self.frame("recheck-training-entry")
        if self.has("training", image) or not self._same_entry(image, entry):
            return False
        box, reward = entry
        x, y, w, h = box
        x, y = x + w // 2, y + h // 2
        self.nav.record("mod_01_02_entry_retry", card_box=box, point=[x, y],
                        reward=[reward.remaining, reward.total], hold_ms=150, evidence=self.proof)
        self.guard()
        if time.monotonic() >= end:
            return False
        self.nav.wait(self.nav.controller.post_swipe(x, y, x, y, 150), PREFIX + "EntryHold")
        return True

    def validate_rules(self, consuming):
        p = self.profile
        if p.get("verified_environment") != TARGET_DISPLAY or not p.get("preview_ready"):
            raise TrainingFailure("preview_profile_not_verified")
        for capture in p.get("captures", []):
            path = ROOT / capture["path"]
            if not asset_matches(ROOT, path, capture["sha256"]):
                raise TrainingFailure("capture_missing_or_changed: " + str(path))
        if not p.get("captures"):
            raise TrainingFailure("real_captures_required")
        if consuming:
            if not p.get("rules_confirmed") or not p.get("consume_ready"):
                raise TrainingFailure("consumption_rules_or_ui_not_verified")
            if self.journal is None:
                raise TrainingFailure("persistent_consumption_journal_required")
            self.journal.require_reconciled()

    def ensure_list(self):
        # Shared non-daily-tab routing is intentionally left to NAV-01.
        self.nav.ensure_state("secret")
        self.verify_list()

    @evidence_boundary("verify_list")
    def verify_list(self):
        self.nav.stable_state("secret")
        self.one("training_card", self.frame("list-card"))

    def reward(self, text):
        if self.profile.get('target_mode') == 'fixed' and self.reward_total is None:
            match = re.fullmatch(r'\s*(\d+)\s*/\s*([1-3])\s*', text)
            if not match:
                raise TrainingFailure('counter_invalid')
            self.reward_total = int(match[2])
        return fraction(text, self.reward_total)

    def valid_confirmation(self, text):
        if self.profile.get('target_mode') == 'fixed':
            return confirmation_level(text, 65) and self.target_confirmed
        return bool(re.fullmatch(self.profile['confirmation_pattern'], text))

    @evidence_boundary("list_reward")
    def list_reward(self):
        self._entry_reward = None
        self.verify_list()
        values = []
        for _ in range(2):
            image = self.frame("list-reward")
            self.one("training_card", image)
            values.append(self.reward(self.text("list_reward", image)))
        if values[0] != values[1]:
            raise TrainingFailure("list_reward_unstable")
        if is_windows_client(self.nav) and values[0].remaining:
            self._entry_reward = values[0]
        return values[0]

    def enter_training(self, *, list_verified=False):
        entry = None
        reward = getattr(self, "_entry_reward", None)
        self._entry_reward = None
        if not list_verified:
            self.verify_list()
        if list_verified or reward is not None:
            image = self.frame("before-enter-training")
            if self.nav.recognize(image) != "secret":
                raise TrainingFailure("entry_list_changed")
            card = self.one("training_card", image)
            if reward is not None:
                if self.reward(self.text("list_reward", image)) != reward:
                    raise TrainingFailure("entry_reward_changed")
                entry = (tuple(card.box), reward)
        self.action("enter_training")
        self.wait_for("training", entry=entry)
        self._layout_pending = is_windows_client(self.nav) and self.profile.get("target_mode") == "fixed"

    def counts(self, image):
        if self.profile.get('target_mode') == 'fixed':
            self.one('training', image)
        reward = self.reward(self.text("reward", image))
        stamina = self.text("stamina", image)
        match = re.fullmatch(r"(\d+)/150", stamina)
        if not match:
            raise TrainingFailure("stamina_invalid")
        return Snapshot(reward, int(match[1]))

    def target(self, image):
        if not self._layout_pending:
            return self._target(image)
        # The PC title can become stable while the Lv65 row is still sliding.
        # Only the first observation after entry can wait for the layout.
        self._layout_pending = False
        end = time.monotonic() + min(2, self.nav.config["state_timeout_seconds"])
        while True:
            self.guard()
            try:
                return self._target(image)
            except TrainingFailure as exc:
                transient = ("recognition_missing_or_ambiguous: target_", "ocr_text_missing: target_",
                             "training_eleven_level65_row_mismatch", "target_ball_not_associated_")
                if not str(exc).startswith(transient) or time.monotonic() >= end:
                    raise
            time.sleep(min(.15, self.nav.config["poll_seconds"]))
            image = self.frame("training-layout")

    def _target(self, image):
        self.one("training", image)
        row = self.one("target_name", image)
        # The reviewed row and blue ball must both occupy the same unique row.
        if self.profile.get('target_mode') == 'fixed':
            level = self.one('target_level', image)
            if level.text.strip() != '65' or abs(level.box[1] - row.box[1]) > 25:
                raise TrainingFailure('training_eleven_level65_row_mismatch')
        else:
            self.one("target_row", image)
        ball = self.one("target_ball", image)
        rx, ry, rw, rh = row.box
        bx, by, bw, bh = ball.box
        if bx <= rx + rw or abs((ry + rh / 2) - (by + bh / 2)) > 18:
            raise TrainingFailure("target_ball_not_associated_with_training_eleven")
        self.target_confirmed = True

    @evidence_boundary("snapshot")
    def snapshot(self):
        values = []
        for _ in range(2):
            image = self.frame("training-state")
            self.target(image)
            values.append(self.counts(image))
        if values[0] != values[1]:
            raise TrainingFailure("training_counters_unstable")
        return values[0]

    def reviewed_cost(self, current):
        image = self.frame("row-cost")
        self.target(image)
        self.one("stamina_icon", image)
        text = self.text("row_cost", image)
        if not re.fullmatch(r"\d+", text) or int(text) != self.profile["stamina_cost"]:
            raise TrainingFailure("target_cost_changed_or_unknown")
        if self.counts(image) != current:
            raise TrainingFailure("preparation_state_changed")
        return int(text)

    def preview_menu(self, current):
        self.target(self.frame("before-ball"))
        self.action("target_ball")
        image = self.wait_for("sweep_menu")
        if self.counts(image) != current:
            raise TrainingFailure("menu_changed_counters")

    def prepare_confirmation(self, current):
        self.preview_menu(current)
        self.action("sweep")
        image = self.wait_for("confirmation")
        text = self.confirmation_text(image)
        if not self.valid_confirmation(text):
            raise TrainingFailure("confirmation_target_or_resources_unverified: " + text)
        if self.counts(image) != current:
            raise TrainingFailure("confirmation_changed_counters")
        if self.has("result", image):
            raise TrainingFailure("preexisting_result")

    def confirmation_text(self, image):
        rec = self.recognition("confirmation_text", image)
        if not rec or not rec.hit:
            raise TrainingFailure("confirmation_text_missing")
        boxes = sorted(rec.filtered_results, key=lambda r: (round(r.box[1] / 15), r.box[0]))
        return "".join(r.text for r in boxes)

    def reserve(self, current, cost):
        self.journal.require_reconciled()
        self.reserved_state = current
        return self.journal.append("reserve", run=str(self.nav.output), stage=self.profile['target'],
                                   before=dict(reward=current.reward.remaining, total=current.reward.total, stamina=current.stamina), cost=cost,
                                   target_mode=self.profile.get("target_mode"), level=65)

    def confirm_once(self):
        image = self.frame("confirm-before")
        self.one("confirmation", image)
        if not self.valid_confirmation(self.confirmation_text(image)):
            raise TrainingFailure("confirmation_changed_before_input")
        if self.counts(image) != self.reserved_state:
            raise TrainingFailure("reserved_state_changed_before_confirmation")
        self.action("confirm")

    def read_repeat_state(self):
        if self.profile.get("repeat_path") != "result":
            raise TrainingFailure("repeat_path_unverified")
        self.wait_for("result")
        values = []
        for _ in range(2):
            image = self.frame("repeat-state")
            self.one("result", image)
            if not self.target_confirmed:
                self.require_resume_context(image)
            values.append(self.counts(image))
        if values[0] != values[1]:
            raise TrainingFailure("repeat_state_unstable")
        return values[0]

    def require_resume_context(self, image):
        # A generic settlement title is insufficient to identify this task/stage.
        # Resume must match the latest verified reward panel from our own journal.
        if self.journal is None or not self.journal.rows or self.journal.rows[-1]["event"] != "verified":
            raise TrainingFailure("resume_requires_prior_verified_training_result")
        proof = self.journal.rows[-1]
        reservation = self.journal.rows[proof["reservation"]]
        path = Path(proof.get("proof_image", ""))
        if (reservation.get("stage") != self.profile['target'] or not path.is_file()
                or hashlib.sha256(path.read_bytes()).hexdigest() != proof.get("proof_file_sha256")):
            raise TrainingFailure("resume_proof_missing_or_changed")
        previous = read_color_image(path)
        saved_roi = proof.get('proof_roi')
        if (previous is None or
                (saved_roi is not None and (saved_roi != [360,75,570,455] or previous.shape[:2] != (455,570))) or
                (saved_roi is None and previous.shape[:2] != (720,1280))):
            raise TrainingFailure("resume_proof_shape_invalid")
        # New receipts already contain the exact reward panel. Old full-frame
        # receipts remain readable; their temporary template is not evidence.
        with tempfile.TemporaryDirectory(prefix='langrisser-resume-') as temporary:
            template = path if saved_roi else Path(temporary)/'panel.png'
            if not saved_roi:
                ok, encoded = cv2.imencode('.png', previous[75:530, 360:930])
                if not ok:
                    raise TrainingFailure("resume_template_write_failed")
                template.write_bytes(encoded.tobytes())
            spec = JTemplateMatch(template=[str(template.resolve())], roi=(350, 65, 590, 475), threshold=[.99])
            detail = self.nav.wait(self.nav.tasker.post_recognition("TemplateMatch", spec, image), PREFIX + "resume_context").get()
        reco = detail.nodes[0].recognition if detail and detail.nodes else None
        current = self.counts(image)
        # MaaFW may return an absolute template twice through its image paths;
        # identical rectangles are one spatial match, distinct matches still fail.
        boxes = {tuple(r.box) for r in reco.filtered_results} if reco and reco.hit else set()
        self.nav.record("resume_context_recognition", task=PREFIX, detail=reco.raw_detail if reco else None)
        if (len(boxes) != 1
                or current.reward.remaining != proof["after"]["reward"]
                or current.stamina < proof["after"]["stamina"]):
            raise TrainingFailure("resume_result_does_not_match_journal")
        self.nav.record("resume_context_verified", task=PREFIX, proof=str(path), reservation=proof["reservation"])
        self.target_confirmed = True

    def reviewed_repeat_cost(self, current):
        image = self.frame("repeat-cost")
        self.one("result", image)
        self.one("result_stamina_icon", image)
        if self.text("row_cost", image) != str(self.profile["stamina_cost"]):
            raise TrainingFailure("repeat_cost_changed_or_unknown")
        if self.counts(image) != current:
            raise TrainingFailure("repeat_state_changed_before_input")
        return self.profile["stamina_cost"]

    def repeat_once(self):
        image = self.frame("repeat-before")
        self.one("result", image)
        if not self.target_confirmed or self.counts(image) != self.reserved_state:
            raise TrainingFailure("reserved_state_changed_before_repeat")
        self.action("repeat")

    def new_result(self, current, cost):
        self.wait_for("result")
        values = []
        for _ in range(2):
            image = self.frame("new-result")
            self.one("result", image)
            values.append(self.counts(image))
        if values[0] != values[1]:
            raise TrainingFailure("result_counters_unstable")
        return values[0]

    def verify_reservation(self, reservation, updated):
        image = self.frame("result-proof")
        self.one("result", image)
        if self.counts(image) != updated:
            raise TrainingFailure("result_changed_before_journal_verification")
        before = self.journal.rows[reservation]
        if (before["event"] != "reserve" or before.get("stage") != self.profile['target']
                or updated.reward.remaining != before["before"]["reward"] - 1
                or before["before"]["stamina"] - updated.stamina != before["cost"]):
            raise TrainingFailure("journal_delta_unverified")
        proof_path = Path(reference(self.nav, image).persist('training_resume_panel', roi=(360,75,570,455)))
        self.journal.append("verified", reservation=reservation,
                            after=dict(reward=updated.reward.remaining, stamina=updated.stamina), evidence=str(self.nav.output),
                            frame_sha256=hashlib.sha256(image.tobytes()).hexdigest(),
                            proof_image=str(proof_path),
                            proof_roi=[360,75,570,455] if not self.nav.offline else None,
                            proof_file_sha256=hashlib.sha256(proof_path.read_bytes()).hexdigest())

    def return_to_list(self):
        image = self.frame("exit-start")
        if self.nav.recognize(image) == "secret":
            self.verify_list()
            return
        if "result" in self.profile["selectors"] and self.has("result", image):
            self.action("dismiss_result")
            image = self.wait_for("training")
        if self.has("sweep_menu", image):
            if not self.profile.get("menu_close_verified"):
                raise TrainingFailure("menu_close_path_not_verified")
            self.action("close_menu")
            image = self.wait_for("training")
            if self.has("sweep_menu", image):
                raise TrainingFailure("menu_did_not_close")
        self.target(image)
        self.action("training_back")
        self.verify_list()

    def record_progress(self, result):
        self.nav.record("training_progress", **result)

    def stop(self):
        self.nav.stop()
