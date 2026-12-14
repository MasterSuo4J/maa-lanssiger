"""UI's normal Gym port adds persistent reservations, without debug authority."""
from shared.evidence import protect
import hashlib
import os
import time
from pathlib import Path
import json

from modules.mod_01_01.engine import SweepFailure, parse_reward
from modules.mod_01_01.maa_port import MaaGymPort
from .audit import indexed_pending, rows
from .clients import WINDOWS_DEVICE_ID


def ensure_windows_gym_list(nav, stopped):
    """A queue may start with the gym or its blessing popup already open."""
    from navigation import NavigationError
    from .recovery import QueueRecovery

    try:
        nav.ensure_daily_list(reset_top=True)
        return
    except NavigationError as error:
        if str(error) != 'NAV02_secret_shell_unverified':
            raise
        # No row has started. Only the identified gym's own back button
        # may close the popup and leave the page. Never resume a confirmation.
        exits = QueueRecovery(nav, 'MOD-01-01', stopped)
        for step in range(2):
            state = exits.classify(nav.last_image)['state']
            if state == 'secret' or (step and state == 'unknown'):
                break
            if state not in ('stage', 'menu'):
                raise
            nav.verify_environment()
            image = exits.capture()
            if exits.classify(image)['state'] != state:
                raise NavigationError('gym_start_page_changed')
            nav.record('gym_start_back', state=state)
            exits.dispatch(exits.exit_action('stage') | {'state': state}, image)
            if step:
                break
            time.sleep(.6)
            exits.capture()
    # As after entering from the city, the list title precedes the sliding
    # daily tab. Wait for two intact observations without another back input.
    nav.finish_daily_entry(reset_top=True)


class GymJournal:
    def __init__(self, path):
        self.path = Path(path)
        self.require_reconciled()

    def require_reconciled(self):
        # History is diagnostic; the current game reward decides execution.
        return indexed_pending(self.path, gym=True)

    def append(self, event, **data):
        data = protect(data)
        records = rows(self.path)
        row = dict(id=len(records), event=event, **data)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("ab", buffering=0) as stream:
            raw = (json.dumps(row, ensure_ascii=False) + "\n").encode("utf8")
            if stream.write(raw) != len(raw):
                raise OSError("gym_journal_short_write")
            os.fsync(stream.fileno())
        return row["id"]


class PlannedGymPort(MaaGymPort):
    def __init__(self, nav, profile, stopped, journal, stage, run_id, plan_hash, expected_reward=None):
        super().__init__(nav, profile, stopped)
        self.journal, self.planned_stage = journal, stage
        self.run_id, self.plan_hash = run_id, plan_hash
        self.expected_reward = expected_reward
        self.first_list_read = True
        self.reservation = None
        self.target_binding = None

    def select_stage(self, configured):
        selection = super().select_stage(configured)
        if selection.fallback or (configured is not None and selection.actual != configured):
            raise SweepFailure('configured_stage_unavailable_no_substitution')
        if self.selected() != selection.actual:
            raise SweepFailure('current_stage_unstable_no_input')
        self.planned_stage = selection.actual
        self.wait_for_layout(self.verify_target_row, ('recognition_missing_or_ambiguous:', 'gym_lv75_'))
        self.target_binding = dict(stage=selection.actual, level=75,
                                   target_mode='current' if configured is None else 'explicit',
                                   run_id=self.run_id, plan_hash=self.plan_hash, evidence=str(self.nav.output))
        callback = getattr(self, 'on_target_bound', None)
        if callback:
            callback(self.target_binding)
        return selection

    def wait_for_layout(self, read, transient_errors):
        config = getattr(self.nav, 'config', {})
        if config.get('address') != WINDOWS_DEVICE_ID:
            return read()
        # On PC the page title appears before both panels slide into position.
        # Re-sample only recognition, and never repeat the entry/selection input.
        deadline=time.monotonic()+config['state_timeout_seconds']
        while True:
            self.guard()
            try:
                return read()
            except SweepFailure as error:
                if not str(error).startswith(transient_errors) or time.monotonic()>=deadline:
                    raise
            time.sleep(min(.2,config['poll_seconds']))

    def selected(self):
        return self.wait_for_layout(super().selected, ('actual_stage_unknown',))

    def verify_target_row(self):
        image = self.frame('bound-lv75-row')
        self.require('gym', image)
        if self.nav.config.get('address') == WINDOWS_DEVICE_ID:
            # The PC Lv75 row uses the same 220KG label across stages, but
            # the Android template misses it. Native OCR can omit the male sign
            # or read it as a 6. The level and same-row orb are independent.
            from maa.pipeline import JOCR
            detail=self.nav.wait(self.nav.tasker.post_recognition('OCR',JOCR(
                roi=(613,520,320,51),expected=['^220KG极致[♂6]?泵感$'],threshold=.8),image),
                'GymWindowsLv75Row').get()
            rec=detail.nodes[0].recognition if detail and detail.nodes else None
            if not rec or not rec.hit or len(rec.filtered_results)!=1:
                raise SweepFailure('gym_lv75_row_unverified')
        else:
            self.require('target_row', image)
        level = self.require('lv75', image)
        # Reuse the reviewed blue-ball selector as recognition only.
        from maa.pipeline import JTemplateMatch
        spec = {k:v for k,v in self.profile['actions']['blessing_ball'].items()
                if k not in ('action', 'recognition')}
        detail = self.nav.wait(self.nav.tasker.post_recognition('TemplateMatch', JTemplateMatch(**spec), image),
                               'UI03_GymBallRow').get()
        rec = detail.nodes[0].recognition if detail and detail.nodes else None
        hits = rec.filtered_results if rec and rec.hit else []
        if (len(hits) != 1 or hits[0].box[0] <= level.box[0]+level.box[2]
                or abs(hits[0].box[1]+hits[0].box[3]/2-level.box[1]-level.box[3]/2) > 25):
            raise SweepFailure('gym_lv75_ball_row_mismatch')

    def open_sweep(self):
        if self.selected() != self.planned_stage:
            raise SweepFailure('bound_current_stage_changed_before_ball')
        self.verify_target_row()
        return super().open_sweep()

    def confirm_once(self):
        if self.selected() != self.planned_stage:
            raise SweepFailure('bound_current_stage_changed_before_confirmation')
        self.verify_stage_confirmation(self.planned_stage)
        return super().confirm_once()

    def click_sweep_menu(self):
        # The UI policy currently authorizes shared tickets only for 05/08.
        # Reusing the legacy port must not introduce an unbudgeted 01 ticket.
        image = self.frame('planned-free-entrance')
        self.require('sweep_menu', image)
        rec = self.recognition('sweep_available', image)
        if not rec or not rec.hit or len(rec.filtered_results) != 1:
            raise SweepFailure('gym_free_sweeps_exhausted_no_ticket_authority')
        self.action('sweep')

    def read_list_reward(self):
        value = super().read_list_reward()
        if self.first_list_read:
            self.first_list_read = False
            if self.expected_reward is not None and parse_reward(value) != self.expected_reward:
                raise SweepFailure("shared_reward_changed_at_stage_checkpoint")
        return value

    def reserve_sweep(self, current, cost):
        self.guard()
        self.journal.require_reconciled()
        if self.selected() != self.planned_stage:
            raise SweepFailure("planned_stage_changed_before_consumption")
        # The reviewed top reward ROI remains visible beneath the confirmation
        # and result overlays. Re-read before EVERY consuming input.
        rewards = [parse_reward(self.text("result_reward")) for _ in range(2)]
        if rewards[0] != current or rewards[1] != current:
            raise SweepFailure("visible_reward_changed_before_consumption")
        if self.last_reward is not None and parse_reward(self.read_result_reward()) != current:
            raise SweepFailure("repeat_reward_changed_before_consumption")
        # Every input is limited by the frozen row policy; no refill service.
        self.reservation = self.journal.append(
            "reserve", run_id=self.run_id, plan_hash=self.plan_hash, stage=self.planned_stage,
            before=dict(reward=current.remaining, total=current.total, stamina=cost.available_stamina),
            cost=cost.stamina, evidence=str(self.nav.output), target_binding=getattr(self,"target_binding",None))
        return self.reservation

    def verify_sweep(self, token, after):
        if token is None or token != self.reservation:
            raise SweepFailure("gym_reservation_invalid")
        before = rows(self.journal.path)[token]
        samples, image = [], None
        for _ in range(2):
            image = self.frame("planned-settlement-proof")
            self.require("result", image)
            if parse_reward(self.text("result_reward", image)) != after:
                raise SweepFailure("gym_settlement_reward_changed_no_retry")
            samples.append(self.read_stamina(image))
        if samples[0] != samples[1] or before["before"]["stamina"] - samples[0] != before["cost"]:
            raise SweepFailure("gym_settlement_stamina_delta_unverified_no_retry")
        self.journal.append("verified", reservation=token,
                            after=dict(reward=after.remaining, total=after.total, stamina=samples[0]),
                            evidence=str(self.nav.output), frame_sha256=hashlib.sha256(image.tobytes()).hexdigest())
        self.reservation = None
