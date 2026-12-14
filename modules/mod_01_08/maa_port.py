"""Law production/preview port; execution reads current game rewards."""
from shared.evidence import capture, reference, checkpoint, protect, keep_recent, derived, evidence_boundary
from shared.provenance import asset_matches
from shared.refill import interrupt_batch_wait_on_refill
import re
import time
from maa.pipeline import JTemplateMatch,JOCR,JColorMatch
from navigation import ROOT
from .engine import PathFailure
from .inspection import LawInspector, canonical
from .zero_path import run_zero_path
from .journal import PathJournal


class MaaPathPort:
    def __init__(self,nav,profile,run_id,expected_reward=None,ticket_budget=None):
        self.nav,self.profile,self.run_id=nav,profile,run_id
        self.inspector=LawInspector(nav,profile)
        self.phase,self.stage='unknown',None
        self.journal=None
        self.before=None
        self.entry_reward=None
        self.repeated=False
        self.expected_reward,self.first_list_read=expected_reward,True
        from shared.tickets import TicketBudget
        self.ticket_budget=ticket_budget if ticket_budget is not None else TicketBudget(0)
        self.before_tickets=None

    def preflight(self,policy):
        self.policy=policy
        if policy.target_mode == 'current':
            if not self.profile.get('production_port_implemented') or not self.profile.get('production_templates'):
                raise PathFailure('current_target_port_missing')
            # Current mode proves the entered row at runtime; it has no object
            # production whitelist and never chooses a historical verified item.
            if policy.mode == 'execute':
                self.journal=PathJournal(ROOT/'runs/mod_01_08/consumption.jsonl')
                self.journal.require_reconciled()
            return
        choices=[s for s in self.profile['stage_catalog'] if s['name']==policy.stage]
        if len(choices)!=1 or not choices[0].get('material_ready'):
            raise PathFailure('selected_stage_material_unverified')
        for capture in choices[0].get('material_evidence',[]):
            path=ROOT/capture['path']
            if not asset_matches(ROOT, path, capture['sha256']):
                raise PathFailure('law_stage_material_changed')
        if policy.mode=='execute':
            self.journal=PathJournal(ROOT/'runs/mod_01_08/consumption.jsonl')
            self.journal.require_reconciled()
            if not self.profile.get('production_port_ready') or not choices[0].get('production_ready'):
                raise PathFailure('law_nonzero_production_validation_pending_no_input')

    def ensure_list(self):
        self.entry_reward=None
        self.nav.ensure_state('secret')
        self.phase='secret'

    @evidence_boundary("verify_list")
    def verify_list(self):
        self.nav.stable_state('secret')

    @evidence_boundary("read_list_reward")
    def read_list_reward(self):
        self.entry_reward=None
        value,self.total=run_zero_path(self.nav)
        if self.first_list_read:
            self.first_list_read=False
            if self.expected_reward is not None and value!=self.expected_reward:
                raise PathFailure('law_shared_reward_changed_at_stage_checkpoint')
        self.entry_reward=(value,self.total)
        return value

    def last_evidence(self):
        return self.inspector.proof or str(self.nav.output)

    def verify_zero_rule(self):
        # Same reviewed reward-only list shortcut as the prior zero_path.
        self.verify_list()

    def enter_card(self):
        reward=self.entry_reward
        self.entry_reward=None
        self.inspector.enter(reward)
        self.phase='stage'

    def read_available_stages(self):
        row=self.inspector.locate(self.policy.stage,reset=True)
        return [row['name']] if row['available'] else []

    def select_stage(self,stage,reset=False):
        self.selected=self.inspector.select(stage,reset=reset)
        if not self.selected.get('material_verified'):
            raise PathFailure('stage_not_open_or_target_unverified')
        self.stage=stage
        return stage

    def bind_current(self):
        self.selected = self.inspector.observe_current()
        self.stage = self.selected['name']
        self.target_binding = dict(stage=self.stage, level=75, target_mode='current',
                                   run_id=self.run_id, observations=self.selected['observations'], evidence=self.last_evidence())
        callback = getattr(self, 'on_target_bound', None)
        if callback:
            self.target_binding = callback(self.target_binding) or self.target_binding
        return self.stage

    def template(self,key,image,roi):
        name=self.profile.get('production_templates',{}).get(key)
        if not name:
            raise PathFailure('law_template_unreviewed: '+key)
        detail=self.nav.wait(self.nav.tasker.post_recognition('TemplateMatch',JTemplateMatch(
            template=[name],roi=roi,threshold=[.95]),image),'MOD_01_08_'+key).get()
        rec=detail.nodes[0].recognition if detail and detail.nodes else None
        hits=list(rec.filtered_results) if rec and rec.hit else []
        if len(hits)!=1:
            raise PathFailure('law_anchor_missing_or_ambiguous: '+key)
        return hits[0]

    def wait_anchor(self,key,roi):
        end=time.monotonic()+self.nav.config['state_timeout_seconds']
        stable=0
        while time.monotonic()<end:
            image=self.inspector.frame('wait-'+key)
            try:
                self.template(key,image,roi)
                stable+=1
                if stable>=2:
                    return image
            except PathFailure:
                stable=0
                if key in ('confirm','result'):
                    interrupt_batch_wait_on_refill(self, 8, image)
            time.sleep(.3)
        raise PathFailure('law_'+key+'_timeout_no_retry')

    def open_sweep_page(self):
        # Recheck selected header and row immediately before using the bound ball.
        self.selected = self.inspector.observe_current(self.stage)
        self.inspector.click(self.selected['observations'][-1]['ball_box'],'OpenBlessing')
        self.wait_anchor('menu',(650,330,310,100))
        self.phase='menu'

    def bound_header(self, image):
        deadline = time.monotonic() + self.nav.config['state_timeout_seconds']
        while True:
            self.inspector.page(image)
            rows = self.inspector.ocr(image, (450,75,740,65), 'BoundHeader')
            headers = [canonical(r['text']) for r in rows if canonical(r['text']).startswith('律定·')]
            if headers == [self.stage]:
                return image
            if headers:
                raise PathFailure('law_bound_current_target_changed_no_input')
            # A scrolling PC announcement can temporarily cover just the header.
            if getattr(self.nav, 'game_window', None) is None or time.monotonic() >= deadline:
                raise PathFailure('law_bound_header_unreadable_no_input')
            self.nav.check_stop()
            time.sleep(.18)
            image = self.inspector.frame('wait-bound-header')

    @evidence_boundary("snapshot")
    def snapshot(self,phase):
        values=[]
        for _ in range(2):
            image=self.inspector.frame(phase+'-state')
            if phase in ('menu','confirmation') and self.stage is not None:
                image = self.bound_header(image)
            if phase=='menu':
                self.template('menu',image,(650,330,310,100))
            elif phase=='confirmation':
                self.template('confirm',image,(665,415,160,85))
                rows=self.inspector.ocr(image,(390,285,480,90),'ConfirmStage')
                text=canonical(''.join(r['text'] for r in sorted(rows,key=lambda r:(round(r['box'][1]/15),r['box'][0]))))
                # Normalize the bounded stage-name field, not the full sentence.
                # The reviewed 鍪→整 OCR alias also occurs inside confirmation text.
                name=re.search(r'【([^【】]+?)Lv[.．]?75】',text)
                if not name or canonical(name.group(1))!=self.stage:
                    raise PathFailure('law_confirmation_stage_or_level_mismatch')
            elif phase=='result':
                self.template('result',image,(520,60,240,85))
            else:
                raise PathFailure('law_snapshot_phase_unknown')
            reward,total=self.inspector.fraction(image,(770,0,65,50),'DailyReward')
            stamina,maximum=self.inspector.fraction(image,(915,0,115,50),'Stamina',allow_overflow=True)
            if total!=self.total or maximum!=150:
                raise PathFailure('law_counter_denominator_changed')
            values.append(dict(reward=reward,total=total,stamina=stamina))
        if values[0]!=values[1]:
            raise PathFailure('law_counters_unstable')
        return values[0]

    def read_sweep_reward(self):
        return self.snapshot('menu')['reward']

    def ticket_stock(self):
        values=[]
        for _ in range(2):
            image=self.inspector.frame('ticket-stock')
            self.template('menu',image,(650,330,310,100))
            import cv2
            crop=derived(self.nav, cv2.resize(image[600:635,780:923],(572,140)), image, (780, 600, (923)-(780), (635)-(600)))
            rows=self.inspector.ocr(crop,(0,0,572,140),'TicketInventory')
            text=canonical(''.join(r['text'] for r in sorted(rows,key=lambda r:r['box'][0])))
            if not text.startswith('扫荡通行证'):raise PathFailure('law_ticket_stock_label_unreadable')
            digits=derived(self.nav, cv2.resize(image[600:635,860:923],(378,210)), image, (860, 600, (923)-(860), (635)-(600)))
            rows=self.inspector.ocr(digits,(0,0,378,210),'TicketDigits')
            numbers=[r['text'].strip() for r in rows if re.fullmatch(r'\d+',r['text'].strip())]
            if len(numbers)!=1:raise PathFailure('law_ticket_stock_unreadable')
            values.append(int(numbers[0]))
        if values[0]!=values[1]:raise PathFailure('law_ticket_stock_unstable')
        return values[0]

    def verify_sweep_context(self,current):
        if self.phase=='result':
            if not self.profile.get('repeat_ready'):
                raise PathFailure('law_repeat_not_verified_no_input')
            self.repeated=True
        elif self.phase=='menu':
            before=self.snapshot('menu')
            if before['reward']!=current or before['stamina']<20:
                raise PathFailure('law_reward_or_stamina_not_ready')
            image=self.inspector.frame('before-sweep-menu')
            free,total=self.inspector.fraction(image,(580,0,70,50),'FreeSweeps')
            self.before_tickets=None
            if free==0:
                self.ticket_budget.require_available('MOD-01-08')
                self.before_tickets=self.ticket_stock()
                if self.before_tickets<1:raise PathFailure('law_ticket_inventory_empty')
                image=self.inspector.frame('before-ticket-button')
                target=self.template('sweep_ticket',image,(750,635,175,70))
                detail=self.nav.wait(self.nav.tasker.post_recognition('ColorMatch',JColorMatch(
                    lower=[[0,90,100]],upper=[[40,255,255]],method=40,roi=tuple(target.box),count=1000,connected=False),image),'LawTicketColor').get()
                if not detail or not detail.nodes or not detail.nodes[0].recognition.hit:
                    raise PathFailure('law_orange_ticket_button_unverified')
            else:
                target=self.template('sweep',image,(620,635,290,70))
            self.inspector.click(target.box,'PrepareConfirmation')
            self.wait_anchor('confirm',(665,415,160,85))
            self.phase='confirmation'
        else:
            raise PathFailure('law_consumption_phase_unknown')
        self.before=self.snapshot(self.phase)
        if self.before['reward']!=current or self.before['stamina']<20:
            raise PathFailure('law_pre_input_counter_changed')

    def reserve(self,current):
        if not self.stage or self.before is None or self.before['reward']!=current:
            raise PathFailure('law_before_state_required')
        if self.before_tickets is not None:self.ticket_token=self.ticket_budget.reserve('MOD-01-08',self.last_evidence())
        self.token=self.journal.reserve(self.run_id,self.stage,self.before,self.last_evidence(),tickets=self.before_tickets,
                                        target_binding=getattr(self,'target_binding',None))
        return self.token

    def sweep_once(self,token):
        if token!=self.token or self.snapshot(self.phase)!=self.before:
            raise PathFailure('law_reserved_state_changed_no_retry')
        image=self.inspector.frame('immediate-before-input')
        key='repeat' if self.repeated else 'confirm'
        roi=(670,540,160,80) if self.repeated else (665,415,160,85)
        target=self.template(key,image,roi)
        self.journal.append('confirm_input',run_id=token,evidence=self.last_evidence())
        self.inspector.click(target.box,'RepeatOnce' if self.repeated else 'ConfirmOnce')
        self.wait_anchor('result',(520,60,240,85))
        self.phase='result'

    def read_result_reward(self):
        self.after=self.snapshot('result')
        return self.after['reward']

    def commit(self,token,after):
        if self.snapshot('result')!=self.after or self.after['reward']!=after:
            raise PathFailure('law_settlement_changed_no_retry')
        proof=self.last_evidence()
        observed=dict(self.after)
        if self.before_tickets is not None:
            image=self.inspector.frame('before-ticket-proof-dismiss')
            self.template('result',image,(520,60,240,85))
            target=self.template('dismiss',image,(460,540,155,80))
            self.inspector.click(target.box,'DismissForTicketProof')
            self.phase='stage'
            # Use the read-only inspector directly: this reconciliation must
            # never trigger the next row's refill hook.
            self.selected=(self.inspector.observe_current(self.stage) if self.policy.target_mode=='current'
                           else self.inspector.select(self.stage,reset=True))
            self.open_sweep_page()
            if self.snapshot('menu')['reward']!=after:
                raise PathFailure('law_reward_changed_during_ticket_proof')
            observed['tickets']=self.ticket_stock()
            proof=dict(result=proof,tickets=self.last_evidence())
        self.journal.commit(token,observed,proof)
        if self.before_tickets is not None:self.ticket_budget.commit(self.ticket_token,proof)

    def return_to_list(self):
        if self.phase=='result':
            image=self.inspector.frame('before-dismiss')
            self.template('result',image,(520,60,240,85))
            target=self.template('dismiss',image,(460,540,155,80))
            self.inspector.click(target.box,'DismissResult')
            self.phase='stage'
        elif self.phase=='menu':
            self.template('menu',self.inspector.frame('before-menu-close'),(650,330,310,100))
            self.nav.wait(self.nav.controller.post_press_key(4),'MOD_01_08_CloseMenu')
            time.sleep(.6)
            self.phase='stage'
        if self.phase!='stage':
            raise PathFailure('law_exit_phase_unknown')
        self.inspector.return_to_list()
        self.phase='secret'

    def stop(self):
        self.nav.stop()
