"""Module-local MaaFramework IO using public navigation and device lease."""
from shared.evidence import capture, reference, checkpoint, protect, keep_recent, derived, evidence_boundary, read_color_image
from shared.provenance import asset_matches
import json
from pathlib import Path
import re
import time

from maa.pipeline import JOCR, JTemplateMatch, JColorMatch
from navigation import ROOT
from runner.clients import is_windows_client
from .engine import TrialFailure, list_swipes
from .journal import ConfirmationJournal
from .cycle import observation, classify

PREFIX = 'MOD_01_06_'
PROFILE = ROOT / 'modules/mod_01_06/profile.json'


def cycle_authorized(profile):
    return (profile.get('cycle_ready') is True
            and profile.get('delegation_policy') == 'daily_until_gray_v1')


def validate_profile(profile, mode='check'):
    if profile.get('task_id') != 'MOD-01-06':
        raise TrialFailure('profile_task_mismatch')
    index = json.loads((ROOT / profile['source_index']).read_text(encoding='utf8'))
    if index.get('task_id') != 'MOD-01-06':
        raise TrialFailure('source_index_task_mismatch')
    for item in index['assets']:
        for key in ('source', 'template'):
            path = ROOT / item[key]
            if not asset_matches(ROOT, path, item[key+'_sha256']):
                raise TrialFailure('source_or_template_missing_or_changed')
    if mode != 'check' and not all(profile.get(k) is True for k in ('card_ready', 'page_ready', 'gesture_verified')):
        raise TrialFailure('entry_profile_unreviewed_no_input')
    if mode == 'execute' and not profile.get('confirmation_ready'):
        raise TrialFailure('confirmation_profile_unreviewed_no_input')
    if profile.get('cycle_ready') and not cycle_authorized(profile):
        raise TrialFailure('cycle_policy_invalid_no_input')
    return index


def matches(nav, image, spec, label):
    detail = nav.wait(nav.tasker.post_recognition('TemplateMatch', JTemplateMatch(
        template=[spec['template']], roi=tuple(spec['roi']),
        threshold=[spec.get('threshold', 0.96)],
        green_mask=spec.get('green_mask', False)), image), PREFIX+label).get()
    rec = detail.nodes[0].recognition if detail and detail.nodes else None
    return list(rec.filtered_results if rec and rec.hit else [])


def ocr(nav, image, roi, label, threshold=0.2):
    detail = nav.wait(nav.tasker.post_recognition('OCR', JOCR(
        roi=tuple(roi), threshold=threshold), image), PREFIX+label).get()
    rec = detail.nodes[0].recognition if detail and detail.nodes else None
    return [dict(text=h.text.strip(), box=list(h.box)) for h in
            (rec.filtered_results if rec and rec.hit else [])]


class MaaTrialPort:
    def __init__(self, nav, profile, run_id):
        self.nav, self.profile, self.run_id = nav, profile, run_id
        if is_windows_client(nav):
            # After Bond, the entire 47px title can be visible at y=651.
            # Include it in both recognition passes, without changing Android.
            self.profile = dict(profile, card=dict(profile['card'], roi=[350, 40, 370, 660]))
        self.evidence, self.serial = [], 0
        self.confirm_input_attempts = 0
        self.cycle_observation = None
        self.cycle_classification = None
        self.journal = ConfirmationJournal(ROOT / 'runs/mod_01_06/confirmations.jsonl')

    def capture(self, label):
        self.serial += 1
        name = f'{self.serial:03d}-{label}'
        image = capture(self.nav, name)
        keep_recent(self.evidence, reference(self.nav, image))
        return image

    def preflight(self, mode, deadline, stopped):
        validate_profile(self.profile, mode)
        self.nav.module_deadline, self.nav.module_stopped = deadline, stopped
        if mode == 'execute':
            if self.profile.get('cycle_skip_ready'):
                self.journal.reconciled_runs()
            else:
                self.journal.require_unused()

    @evidence_boundary("delegation_state")
    def delegation_state(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        # The completed page has no countdown or delegation button. Observe
        # its explicit message before trying to parse the active-cycle UI.
        image=self.capture('weekly-status')
        if not self.page_on(image):
            raise TrialFailure('cycle_page_unverified')
        if self.weekly_completed_on(image):
            image=self.capture('weekly-completed-check')
            if not self.page_on(image) or not self.weekly_completed_on(image):
                raise TrialFailure('weekly_completion_unstable')
            self.cycle_classification='weekly_trials_completed'
            self.nav.record('weekly_trials_completed',evidence=self.evidence[-2:])
            return 'weekly_trials_completed'
        baseline=self.profile.get('cycle_baseline')
        if not baseline:
            raise TrialFailure('cycle_baseline_missing_no_input')
        observations=[]
        buttons=[]
        for _ in range(2):
            image=self.capture('cycle-countdown')
            if not self.page_on(image):
                raise TrialFailure('cycle_page_unverified')
            rows=ocr(self.nav,image,(590,55,270,40),'ResetCountdown')
            self.nav.record('reset_countdown_ocr',rows=rows,evidence=self.evidence[-1])
            text=''.join(row['text'] for row in sorted(rows,key=lambda r:(r['box'][1],r['box'][0])))
            observations.append(observation(text,datetime.now(ZoneInfo('Asia/Shanghai')).isoformat(),self.evidence[-1]))
            buttons.append(self.delegation_button_state(image))
        if classify(observations[0],observations[1])!='same_cycle':
            raise TrialFailure('reset_countdown_unstable')
        self.cycle_observation=observations[-1]
        try:state=self.journal.cycle_state(self.cycle_observation,baseline,self.profile['source_confirmation_run'])
        except TrialFailure as error:
            self.nav.record('historical_cycle_note',reason=str(error))
            state='daily_available'
        self.cycle_classification=state
        self.nav.record('delegation_cycle',classification=state,observation=observations[-1],
                        source_confirmation_run=self.profile['source_confirmation_run'])
        if buttons[0]!=buttons[1] or buttons[0] not in ('available','gray'):
            raise TrialFailure('delegate_button_state_unverified_no_input')
        if buttons[0]=='gray':
            self.journal.record_gray(self.cycle_observation,baseline,self.profile['source_confirmation_run'],self.evidence[-2:])
            return 'gray_recorded_this_cycle'
        if state=='already_attempted_today':
            return state
        return 'daily_delegation_authorized' if cycle_authorized(self.profile) else 'new_cycle_requires_confirmation'

    def weekly_completed_on(self,image):
        rows=ocr(self.nav,image,(480,350,310,70),'WeeklyCompleted',threshold=.9)
        self.nav.record('weekly_completed_ocr',rows=rows,evidence=self.evidence[-1])
        return len(rows)==1 and re.sub(r'\s','',rows[0]['text'])=='已完成所有试炼'

    def color_on(self,image,roi,lower,upper,count,label):
        detail=self.nav.wait(self.nav.tasker.post_recognition('ColorMatch',JColorMatch(
            lower=[lower],upper=[upper],method=40,roi=tuple(roi),count=count,connected=False),image),PREFIX+label).get()
        rec=detail.nodes[0].recognition if detail and detail.nodes else None
        return bool(rec and rec.hit)

    def delegation_button_state(self,image):
        spec=self.profile['delegate_state']
        blue=self.color_on(image,spec['roi'],[90,80,30],[130,255,255],spec['blue_count'],'DelegateBlue')
        gray=self.color_on(image,spec['roi'],[0,0,0],[179,25,255],spec['gray_count'],'DelegateGray')
        if blue and not gray and self.box_on(image,'delegate_button'):
            return 'available'
        if gray and not blue:
            rows=ocr(self.nav,image,spec['label_roi'],'GrayDelegateLabel')
            label=''.join(r['text'] for r in sorted(rows,key=lambda r:(r['box'][1],r['box'][0])))
            self.nav.record('gray_delegate_label',rows=rows,evidence=self.evidence[-1])
            if re.sub(r'\s','',label)=='委托试炼':
                return 'gray'
        return 'unknown'

    def require_current_cycle(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        if not cycle_authorized(self.profile) or self.cycle_observation is None:
            raise TrialFailure('cycle_context_required_no_input')
        # Do not send a confirmation through an uncertain reset boundary.
        if datetime.now(ZoneInfo('Asia/Shanghai')) >= datetime.fromisoformat(self.cycle_observation['reset_lower']):
            raise TrialFailure('cycle_reset_boundary_no_input')
        if (datetime.now(ZoneInfo('Asia/Shanghai')).date()
                != datetime.fromisoformat(self.cycle_observation['observed_at']).astimezone(ZoneInfo('Asia/Shanghai')).date()):
            raise TrialFailure('delegation_day_changed_no_input')

    @evidence_boundary("observe_button_after_confirmation")
    def observe_button_after_confirmation(self):
        # This records availability only; business success still follows the
        # user's default rule. Unknown color never becomes a gray weekly lock.
        from datetime import datetime
        from zoneinfo import ZoneInfo
        observations=[]
        for _ in range(2):
            image=self.capture('after-delegation-button')
            if not self.page_on(image) or self.delegation_button_state(image)!='gray':
                return
            rows=ocr(self.nav,image,(590,55,270,40),'AfterResetCountdown')
            try:
                observations.append(observation(''.join(r['text'] for r in sorted(rows,key=lambda r:(r['box'][1],r['box'][0]))),
                    datetime.now(ZoneInfo('Asia/Shanghai')).isoformat(),self.evidence[-1]))
            except TrialFailure:
                return
        if (classify(observations[0],observations[1])=='same_cycle'
                and classify(self.cycle_observation,observations[-1])=='same_cycle'):
            self.after_gray_cycle=observations[-1]
            self.after_gray_evidence=self.evidence[-2:]

    def ensure_list(self):
        self.nav.ensure_state('secret')

    def box_on(self, image, key):
        found = matches(self.nav, image, self.profile[key], key)
        if len(found) > 1:
            raise TrialFailure(key+'_ambiguous_no_input')
        return tuple(found[0].box) if found else None

    def card_on(self, image):
        return self.box_on(image, 'card')

    def enter_card(self):
        swipes = list_swipes()
        for segment in range(len(swipes)+1):
            self.nav.stable_state('secret')
            box = self.card_on(self.capture('list-'+str(segment)))
            if box:
                self.nav.verify_environment()
                self.nav.stable_state('secret')
                box = self.card_on(self.capture('immediate-before-enter'))
                if not box:
                    raise TrialFailure('card_changed_before_input')
                self.click(box, 'EnterCard')
                time.sleep(0.8)
                return
            if segment == len(swipes):
                break
            self.nav.verify_environment()
            self.nav.record('list_swipe', segment=segment+1, pixels=400, cumulative_pixels=400*(segment+1))
            self.nav.wait(self.nav.controller.post_swipe(*swipes[segment]), PREFIX+'ListSwipe')
            time.sleep(0.6)
        raise TrialFailure('card_missing_after_800px_no_retry')

    def page_on(self, image):
        if not all(self.box_on(image, key) for key in ('page_title', 'page_back')):
            return False
        # Correlation alone also matches darkened pages behind modal dialogs.
        # Require the sampled title's bright pixels via native Maa recognition.
        detail = self.nav.wait(self.nav.tasker.post_recognition('ColorMatch', JColorMatch(
            lower=[[150, 150, 150]], upper=[[255, 255, 255]],
            roi=(1010, 0, 260, 60), count=1300, connected=False), image), PREFIX+'PageBrightness').get()
        rec = detail.nodes[0].recognition if detail and detail.nodes else None
        return bool(rec and rec.hit)

    def confirmation_on(self, image):
        # The target name is centered with the fixed phrase, so its prefix moves
        # horizontally inside the dialog. Keep the full phrase and threshold;
        # the page title establishes ownership even on the dimmed background.
        return all(self.box_on(image, key) for key in (
            'confirm_phrase', 'dialog_corner', 'confirm_button', 'cancel_button', 'page_title'))

    def result_on(self, image):
        return self.profile.get('result_ready') and all(
            self.box_on(image, key) for key in ('result_title', 'result_corner'))

    def insufficient_on(self, image):
        # Only the specifically authorized insufficient-stamina text is accepted.
        # Other resource/replenishment menus remain unknown and receive no input.
        rows = ocr(self.nav, image, (350, 180, 580, 350), 'InsufficientOCR')
        text = ''.join(h['text'] for h in sorted(rows, key=lambda h:(h['box'][1],h['box'][0])))
        cancel = [h['box'] for h in rows if h['text'] == '取消']
        return cancel[0] if '体力不足' in text and len(cancel) == 1 and not self.confirmation_on(image) else None

    def stable(self, predicate, label):
        end, count, sample = time.monotonic()+15, 0, 0
        while time.monotonic() < end:
            sample += 1
            count = count+1 if predicate(self.capture(label+'-'+str(sample))) else 0
            if count >= 2:
                return
            time.sleep(0.25)
        raise TrialFailure(label+'_unverified_no_input')

    def verify_page(self):
        def unoverlaid(image):
            return self.page_on(image) and not self.confirmation_on(image)
        self.stable(unoverlaid, 'trial_page')

    def click(self, box, label):
        self.nav.check_stop()
        if label == 'ConfirmOnce':
            checkpoint(self.nav, 'before_delegation_confirmation')
        x,y,w,h = box
        self.nav.record('input_attempt', task='MOD-01-06', label=label, box=list(box))
        self.nav.wait(self.nav.controller.post_click(x+w//2, y+h//2), PREFIX+label)

    def open_delegation(self):
        self.verify_page()
        if self.delegation_state()!='daily_delegation_authorized':
            raise TrialFailure('cycle_changed_before_delegation_no_input')
        self.nav.verify_environment()
        image = self.capture('immediate-before-delegate')
        if not self.page_on(image) or self.confirmation_on(image):
            raise TrialFailure('page_changed_before_delegation')
        box = self.box_on(image, 'delegate_button')
        if not box:
            raise TrialFailure('delegate_unavailable_no_input')
        self.click(box, 'Delegate')
        time.sleep(0.6)

    @evidence_boundary("verify_confirmation")
    def verify_confirmation(self):
        self.stable(self.confirmation_on, 'delegation_confirmation')

    def reserve_confirmation(self):
        self.verify_confirmation()
        self.require_current_cycle()
        return self.journal.reserve(self.run_id, self.evidence,cycle=self.cycle_observation,
                                    baseline=self.profile['cycle_baseline'],
                                    source_run=self.profile['source_confirmation_run'])

    def confirm_once(self, token):
        if token is not getattr(self.journal, 'token', None) or self.confirm_input_attempts:
            raise TrialFailure('unique_confirmation_reservation_required')
        self.nav.verify_environment()
        image = self.capture('immediate-before-confirm')
        if not self.confirmation_on(image):
            raise TrialFailure('confirmation_changed_no_input')
        box = self.box_on(image, 'confirm_button')
        self.require_current_cycle()
        self.nav.check_stop()
        self.confirm_input_attempts += 1
        self.click(box, 'ConfirmOnce')

    @evidence_boundary("observe_after_confirmation")
    def observe_after_confirmation(self):
        time.sleep(0.8)
        end, previous, stable = time.monotonic()+10, None, 0
        while time.monotonic() < end:
            image = self.capture('after-confirm')
            if self.insufficient_on(image):
                state = 'insufficient'
            elif self.result_on(image):
                state = 'result'
            elif self.confirmation_on(image):
                state = 'confirmation'
            elif self.page_on(image):
                state = 'page'
            else:
                state = 'unknown'
            stable = stable+1 if state == previous else 1
            previous = state
            if stable >= 2 and state in ('page', 'insufficient', 'result'):
                self.nav.record('after_confirmation', state=state, success_rule='user_default_success_except_insufficient')
                return state
            time.sleep(0.4)
        return 'unknown'

    def dismiss_result(self):
        if not self.profile.get('result_dismiss_ready'):
            raise TrialFailure('result_dismissal_unreviewed_no_input')
        self.stable(self.result_on, 'delegation_result')
        self.nav.verify_environment()
        if not self.result_on(self.capture('immediate-before-dismiss')):
            raise TrialFailure('result_changed_no_input')
        self.click(tuple(self.profile['result_dismiss_target']), 'DismissResult')
        time.sleep(0.6)
        self.verify_page()

    def resume_result(self):
        token = self.journal.pending()
        if not re.fullmatch(r'\d{8}-\d{6}-\d{6}', token['run_id']):
            raise TrialFailure('pending_run_id_invalid_no_input')
        source = json.loads((ROOT/'runs/mod_01_06'/token['run_id']/'result.json').read_text(encoding='utf8'))
        if source.get('task_id') != 'MOD-01-06' or source.get('confirm_input_attempts') != 1:
            raise TrialFailure('pending_confirmation_input_not_proven')
        if not self.proven_result_source(source, token['run_id']):
            raise TrialFailure('pending_settlement_not_proven_no_input')
        self.stable(lambda image: self.result_on(image) or (
            self.page_on(image)
            and not self.confirmation_on(image)), 'resume_result_or_page')
        self.nav.record('resume_result', source_run_id=token['run_id'], new_confirmation_inputs=0)
        return token

    def proven_result_source(self, source, run_id):
        directory = (ROOT/'runs/mod_01_06'/run_id).resolve()
        for name in source.get('evidence', []):
            if isinstance(name, dict):
                name = name.get('path')
            if not name:
                continue
            path = Path(name).resolve()
            if not path.is_relative_to(directory) or path.suffix != '.png' or not path.is_file():
                continue
            image = read_color_image(path)
            if image is not None and image.shape[:2] != (720,1280):
                from shared.evidence import restore_crop
                image = restore_crop(path, directory/'evidence.jsonl')
            if image is not None and self.result_on(image):
                return True
        return False

    def finish_pending_result(self):
        if self.result_on(self.capture('pending-result-context')):
            self.dismiss_result()
        else:
            self.verify_page()

    def cancel_insufficient(self):
        self.stable(self.insufficient_on, 'insufficient_dialog')
        self.nav.verify_environment()
        box = self.insufficient_on(self.capture('immediate-before-cancel'))
        if not box:
            raise TrialFailure('insufficient_dialog_changed_no_input')
        self.click(box, 'CancelInsufficient')
        time.sleep(0.6)
        self.verify_page()

    def return_to_list(self):
        if not self.profile.get('return_ready'):
            raise TrialFailure('return_path_unreviewed_no_input')
        self.verify_page()
        self.nav.verify_environment()
        image = self.capture('immediate-before-return')
        if not self.page_on(image) or self.confirmation_on(image):
            raise TrialFailure('return_context_changed_no_input')
        self.click(self.box_on(image, 'page_back'), 'Return')
        self.nav.stable_state('secret')

    @evidence_boundary("verify_list")
    def verify_list(self):
        self.nav.stable_state('secret')
        self.capture('final-secret')
        # The extra legacy final capture has no recognition call of its own.
        # Keep its page-header context explicitly; the stable pair is saved
        # separately by this method's checkpoint decorator.
        proof = reference(self.nav)
        if hasattr(proof, 'persist'):
            proof.persist('exit_header_context', roi=(0,0,1280,160))

    def settle(self, token, outcome):
        self.journal.settle(token, outcome, self.evidence)
        if getattr(self,'after_gray_cycle',None):
            self.journal.record_gray(self.after_gray_cycle,self.profile['cycle_baseline'],
                                     self.profile['source_confirmation_run'],self.after_gray_evidence)

    def stop(self):
        self.nav.stop()
