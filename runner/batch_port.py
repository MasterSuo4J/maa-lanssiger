"""Module-owned MaaFramework actions exposed as reward-boundary batch IO."""
from shared.evidence import capture, reference, checkpoint, protect, keep_recent, derived, EvidenceStore
import re
import time
from .batch import ResourceBlocked


def fraction(text):
    m=re.fullmatch(r'\s*([0-3])\s*/\s*([1-3])\s*',text)
    if not m or int(m[1])>int(m[2]):raise RuntimeError('daily_reward_unreadable')
    return dict(remaining=int(m[1]),total=int(m[2]))


class BatchPort:
    def __init__(self,number,port,task,row,context):
        self.n,self.p,self.task,self.row,self.context=number,port,task,row,context
        self.actual=None;self.level={1:75,2:65,3:75,4:None,5:70,7:70,8:75}[number]
        self.cost={1:20,2:10,3:30,4:20,5:20,7:20,8:20}[number]
        self.entered=False;self.total=None;self.ticket_before=None;self.ticket_token=None
        self.ticket_used=False;self.resume_confirmation=False
        self.ticket_entrance=False
        self.observation_seq=0
        self.refill_recovery=None
        self.daily_list_verified = context.get('daily_list_verified', False)

    def evidence(self):
        p=self.p
        if isinstance(getattr(p.nav, 'evidence_store', None), EvidenceStore):
            return checkpoint(p.nav, 'batch_boundary', count=2)
        if self.n==8:return p.last_evidence()
        return getattr(p,'proof',None) or str(p.nav.output)

    def save_failure(self, reason):
        nav = getattr(self.p, 'nav', None)
        if isinstance(getattr(nav, 'evidence_store', None), EvidenceStore):
            nav.save_failure(reason)

    def start(self):
        p,n=self.p,self.n
        list_ready = self.daily_list_verified and (
            n in (1, 2, 3) or (n in (4, 5, 7, 8) and self.context.get('windows_client')))
        self.daily_list_verified = False
        if not list_ready:
            p.ensure_list()
        elif n == 1:
            # The standalone gym ensure_list also validates the sampled profile.
            p.validate_profile(list_only=True)
        elif n in (4, 5, 7, 8):
            # NAV-02 already established the daily tab. Each lower card locator
            # still verifies the current secret page and takes fresh frames.
            p.phase = 'secret'
        if n==7:
            p.open_card()
            p.phase='temple';self.actual='Lv70扫荡';self.entered=True
            before=self.temple_reward()
            checkpoint(p.nav, 'initial_reward')
        else:
            if n==1:before=fraction(p.read_list_reward())
            elif n in (2,3):
                reward=p.list_reward();before=dict(remaining=reward.remaining,total=reward.total)
            elif n in (4,5):before=dict(remaining=p.list_reward(),total=None)
            else:
                before=dict(remaining=p.read_list_reward(),total=p.total)
            checkpoint(p.nav, 'initial_reward', count=2)
            if before['remaining']:
                entry_options = {'list_verified': True} if list_ready else {}
                if n==1:
                    p.enter_gym();selection=p.select_stage(None if self.task.target_mode=='current' else self.row.stage_key)
                    self.actual=selection.actual
                elif n==2:
                    p.enter_training(**entry_options);p.target(p.frame('batch-target'));self.actual=p.profile['target']
                elif n==3:self.actual=p.enter_trial(**entry_options)
                elif n==4:
                    self.actual=p.enter_treasure()
                    self.treasure_keys=before['remaining']
                elif n==5:p.enter_land();self.actual='Lv70扫荡'
                else:
                    p.enter_card()
                    self.actual=p.bind_current() if self.task.target_mode=='current' else p.select_stage(self.row.stage_key)
                self.entered=True
        reward_max = p.profile.get('reward_max', 3) if n == 4 else 3
        if type(before['remaining']) is not int or not 0<=before['remaining']<=reward_max:
            raise RuntimeError('daily_reward_out_of_range')
        if before['total'] is not None and before['total'] not in (1,2,3):
            raise RuntimeError('daily_reward_denominator_invalid')
        expected=self.context.get('previous_reward')
        if expected is not None:
            previous=expected.get('remaining') if isinstance(expected,dict) else expected
            if previous!=before['remaining']:raise RuntimeError('shared_daily_reward_changed')
        self.total=before['total']
        return before

    def prepare(self):
        p,n=self.p,self.n
        if n==1:
            if p.selected()!=self.actual:raise RuntimeError('refill_bound_gym_changed_no_input')
            p.verify_target_row();p.action('blessing_ball');p.wait_for('sweep_menu')
            opening = self.blessing_entry()
            if opening is None:
                p.wait_for('debug_confirmation')
            else:
                p.wait_for('debug_confirmation', blessing=opening)
            p.verify_stage_confirmation(self.actual)
        elif n==2:
            p.target(p.frame('batch-before-ball'));p.action('target_ball');p.wait_for('sweep_menu')
            self.blessing_entry();image=p.wait_for('confirmation')
            if not p.valid_confirmation(p.confirmation_text(image)):raise RuntimeError('batch_confirmation_target_invalid')
        elif n==3:
            p.open_menu();self.blessing_entry();p.wait_page('confirmation');p.confirmation(p.frame('batch-confirmation'))
        elif n==4:
            from shared.stamina import RefillError
            try:
                p.prepare_direct_sweep(self.treasure_keys, self.context.get('refill'))
            except RefillError as error:
                if str(error) in ('insufficient_stamina_no_refill', 'hamburger_inventory_empty',
                                  'hamburger_daily_limit_reached'):
                    raise ResourceBlocked(str(error)) from error
                raise
        elif n==5:
            if self.context.get('windows_client'):
                self.open_windows_bond_menu()
            else:
                self.bond_target_ball(p.frame('batch-lv70'))
                p.action('ball')
            self.bond_menu()
            if self.ticket_entrance:p.ticket_menu.click()
            else:p.action('sweep')
            image=p.frame('batch-confirm')
            p.match('confirm_corner',image,(330,175,100,110))
            p.match('confirm_lv70',image,(555,305,310,80));p.match('confirm_button',image,(645,405,200,105))
            p.phase='confirm'
        elif n==7:
            from modules.mod_01_07.maa_port import inspect_confirmation
            image=capture(p.nav, 'batch-temple-lv70');p.target_row(image)
            p.click('Lv70Blue','mod_01_07/lv70_blue.png',(950,505,85,85),(18,18,-36,-36))
            p.phase='menu'
            self.open_temple_confirmation()
            p.wait_page('Confirm','mod_01_07/confirm_button.png',(665,415,160,85))
            inspect_confirmation(p.nav,p.profile);p.phase='confirm'
        else:
            p.open_sweep_page();image=p.inspector.frame('batch-law-menu')
            try:target=p.template('sweep',image,(620,635,290,70))
            except Exception:
                target=p.template('sweep_ticket',image,(750,635,175,70))
                self.ticket_entrance=True
            p.inspector.click(target.box,'BatchPrepareConfirmation')
            p.wait_anchor('confirm',(665,415,160,85));p.phase='confirmation'
            self.law_confirmation()

    def bond_target_ball(self,image):
        p=self.p
        p.match('land',image,(1000,0,280,95))
        label=p.match('lv70_label',image,(600,500,235,90))
        # PC scroll settling shifts the same rendered orb by fractional pixels.
        # Four captured frames score .921-.983 with this original template.
        if self.context.get('windows_client'):
            ball=p.match('lv70_ball',image,(980,505,70,80),.90)
        else:
            ball=p.match('lv70_ball',image,(980,505,70,80))
        if ball.box[0]<=label.box[0]+label.box[2] or abs(ball.box[1]-label.box[1])>35:
            raise RuntimeError('bond_batch_target_row_mismatch')
        return tuple(ball.box)

    def open_windows_bond_menu(self):
        from shared.refill import CommonStaminaUI
        from shared.refill_context import classify_landing
        p=self.p
        ui=CommonStaminaUI(p.nav,5,inventory_only=True,module_profile=p.profile)
        deadline=time.monotonic()+p.nav.config['state_timeout_seconds']
        next_input=0
        previous=None
        attempts=0
        while time.monotonic()<deadline:
            image=p.frame('windows-bond-menu-or-row')
            landing=classify_landing(ui,p.profile,image)
            if landing=='menu':
                return
            if landing!='stage':
                raise RuntimeError('bond_unexpected_page_after_blessing_ball')
            current=self.bond_target_ball(image)
            if attempts<2 and current==previous and time.monotonic()>=next_input:
                x,y,w,h=current
                point=(x+w//2,y+h//2)
                p.nav.check_stop()
                p.nav.verify_environment()
                p.nav.record('bond_open_blessing',point=point,attempt=attempts+1,evidence=p.proof)
                if attempts:
                    p.nav.wait(p.nav.controller.post_swipe(*point,*point,150),'WindowsBondReopenBlessing')
                else:
                    p.nav.wait(p.nav.controller.post_click(*point),'WindowsBondOpenBlessing')
                attempts+=1
                next_input=time.monotonic()+1
                previous=None
            else:
                previous=current
            time.sleep(p.nav.config['poll_seconds'])
        raise RuntimeError('bond_blessing_menu_timeout')

    def bond_menu(self):
        p=self.p;image=p.frame('batch-bond-menu');p.match('menu',image,(695,325,290,105));p.phase='menu'
        try:p.match('sweep',image,(700,625,230,80));p.ticket_before=None
        except Exception:
            p.ticket_menu.orange(image)
            self.ticket_entrance=True

    def blessing_entry(self):
        """All stages may use the actual ticket entrance; no stock or budget."""
        from shared.maa_tickets import TicketMenu
        from maa.pipeline import JTemplateMatch
        p=self.p;key='sweep_menu' if self.n in (1,2) else 'menu'
        def menu(image):
            return p.require(key,image) if self.n==1 else p.one(key,image)
        image=p.frame('batch-blessing-entrance')
        title=menu(image)
        spec=p.profile['actions']['sweep']
        params=JTemplateMatch(**{k:v for k,v in spec.items() if k in ('template','roi','threshold')})
        d=p.nav.wait(p.nav.tasker.post_recognition('TemplateMatch',params,image),'BatchFreeSweepEntrance').get()
        rec=d.nodes[0].recognition if d and d.nodes else None
        if rec and rec.hit and len(rec.filtered_results)==1:
            after = p.action('sweep')
            # Only the initial blue gym entrance opens a non-consuming dialog
            # here. Never carry this observation into refill or repeat paths.
            if self.n == 1 and self.context.get('windows_client') and self.refill_recovery is None:
                return self.actual, tuple(title.box), tuple(rec.filtered_results[0].box), after
        else:
            TicketMenu(p.nav,None,menu_validator=menu).click();self.ticket_entrance=True

    def temple_free_menu(self):
        from modules.mod_01_07.maa_port import _match_one
        p=self.p;image=capture(p.nav, 'batch-temple-menu-entrance')
        _match_one(p.nav,image,'mod_01_07/menu_title.png',(680,340,280,80),.95,'BatchTempleMenu')
        try:_match_one(p.nav,image,'mod_01_07/menu_blue_leviathan.png',(700,635,210,70),.95,'BatchTempleFree')
        except Exception:
            _match_one(p.nav,image,'mod_01_07/menu_orange.png',(790,635,165,70),.95,'BatchTempleTicket')
            self.ticket_entrance=True
            return 'ticket'
        return 'free'

    def open_temple_confirmation(self):
        entrance = self.temple_free_menu()
        if entrance == 'ticket':
            name, template, roi = 'SweepTicket', 'mod_01_07/menu_orange.png', (790,635,165,70)
        else:
            name, template, roi = 'Sweep', 'mod_01_07/menu_blue_leviathan.png', (700,635,210,70)
        if self.context.get('windows_client'):
            self.p.hold_menu_button(name, template, roi)
        else:
            self.p.click(name, template, roi, (40,15,-80,-30))

    def ready_confirmation(self):
        p,n=self.p,self.n
        recovery=self.refill_recovery
        if recovery:
            recovery.validate(self.actual,self.level)
            if recovery.ready:raise RuntimeError('refill_recovery_already_prepared_no_retry')
            if recovery.landing=='stage':self.prepare()
            elif recovery.landing=='menu':self.confirmation_from_menu()
            elif recovery.landing!='confirmation':raise RuntimeError('refill_recovery_page_not_supported')
        self.verify_confirmation()
        if recovery:recovery.ready=True

    def verify_confirmation(self):
        p,n=self.p,self.n
        if n==1:
            if p.selected()!=self.actual:raise RuntimeError('refill_bound_gym_changed_no_input')
            p.wait_for('debug_confirmation');p.verify_stage_confirmation(self.actual)
        elif n==2:
            image=p.wait_for('confirmation')
            if not p.valid_confirmation(p.confirmation_text(image)):raise RuntimeError('batch_confirmation_target_invalid')
        elif n==3:p.wait_page('confirmation');p.confirmation(p.frame('batch-confirmation-resumed'))
        elif n==5:
            image=p.frame('batch-confirmation-resumed')
            p.match('land',image,(1000,0,280,95));p.match('confirm_corner',image,(330,175,100,110))
            p.match('confirm_lv70',image,(555,305,310,80));p.match('confirm_button',image,(645,405,200,105));p.phase='confirm'
        elif n==7:
            from modules.mod_01_07.maa_port import inspect_confirmation
            p.wait_page('Confirm','mod_01_07/confirm_button.png',(665,415,160,85));p.phase='confirm'
            inspect_confirmation(p.nav,p.profile)
        elif n==8:
            p.wait_anchor('confirm',(665,415,160,85));p.phase='confirmation';self.law_confirmation()
        elif n==4:p.one('treasure',p.frame('batch-treasure-resumed'))

    def confirmation_from_menu(self):
        """Use an observed blessing panel without clicking the row underneath."""
        p,n=self.p,self.n
        if n in (1,2,3):
            if n==1 and p.selected()!=self.actual:raise RuntimeError('refill_bound_gym_changed_no_input')
            # The blessing panel occludes the row in 02/03. Its new sweep
            # confirmation, checked below, must establish the bound level.
            self.blessing_entry()
        elif n==5:
            self.bond_menu()
            if self.ticket_entrance:p.ticket_menu.click()
            else:p.action('sweep')
        elif n==7:
            self.open_temple_confirmation()
        elif n==8:
            image=p.bound_header(p.inspector.frame('batch-law-restored-menu'))
            p.template('menu',image,(650,330,310,100))
            try:target=p.template('sweep',image,(620,635,290,70))
            except Exception:
                target=p.template('sweep_ticket',image,(750,635,175,70));self.ticket_entrance=True
            p.inspector.click(target.box,'BatchPrepareConfirmation')
        else:raise RuntimeError('refill_menu_path_not_supported')

    def law_confirmation(self):
        # Only the bound task/level question is checked, no counters or stamina.
        from modules.mod_01_08.inspection import canonical
        p=self.p
        image=p.bound_header(p.inspector.frame('batch-law-confirmation'))
        rows=p.inspector.ocr(image,(390,285,480,90),'BatchConfirmQuestion')
        text=''.join(r['text'] for r in sorted(rows,key=lambda r:(round(r['box'][1]/15),r['box'][0])))
        targets=re.findall(r'【([^【】]+?)Lv[.．]?75】',canonical(text),re.IGNORECASE)
        if len(targets)!=1 or canonical(targets[0])!=p.stage:
            raise RuntimeError('law_batch_confirmation_target_invalid')
        return image

    def prepare_next(self):
        if self.n != 8:
            return
        p=self.p
        if not p.profile.get('batch_reentry_ready') or p.phase != 'result':
            raise RuntimeError('law_batch_reentry_not_ready')
        # A result already recorded by SweepBatch must be dismissed before the
        # next input. Reuse the reviewed cancel/row/menu/confirmation path;
        # never treat a still-visible old settlement as a new sweep result.
        image=p.inspector.frame('batch-law-before-reentry')
        p.template('result',image,(520,60,240,85))
        target=p.template('dismiss',image,(460,540,155,80))
        p.inspector.click(target.box,'BatchDismissForNext')
        p.phase='stage'
        self.prepare()  # observes the bound stage/Lv75 twice, without selection

    def sweep(self,repeated):
        p,n=self.p,self.n
        # A recovery may only submit a newly validated confirmation (or the
        # treasure's reviewed direct stage input), never an old settlement.
        if self.refill_recovery:
            recovery=self.refill_recovery
            if (not recovery.ready or (repeated and recovery.operation!='prepare_next')
                    or self.actual!=recovery.stage or self.level!=recovery.level
                    or recovery.journal.pending is None
                    or recovery.journal.seen!=recovery.completed
                    or (recovery.reservation is not None and recovery.journal.pending!=recovery.reservation)
                    or recovery.journal.rows[recovery.journal.pending]['target']!=dict(stage=self.actual,level=self.level)
                    or recovery.journal.rows[recovery.journal.pending]['count']-recovery.completed!=recovery.remaining
                    or recovery.journal.attempts-recovery.journal.blocked!=recovery.completed+1):
                raise RuntimeError('refill_new_confirmation_required_no_retry')
            repeated=False
            self.verify_confirmation()
            self.refill_recovery=None
        if repeated and n in (4,5,7):
            raise RuntimeError('repeat_path_not_open')
        if n==1:
            if repeated:
                p.require('result');p.action('repeat')
                state=p.outcome(('result','debug_confirmation','stamina_title'))
                self.resume_confirmation=state=='debug_confirmation'
                if state=='stamina_title':raise RuntimeError('batch_result_missing')
                if self.resume_confirmation:p.verify_stage_confirmation(self.actual);p.action('confirm')
            else:p.verify_stage_confirmation(self.actual);p.action('confirm')
            p.wait_for('result')
        elif n==2:
            p.one('result' if repeated else 'confirmation',p.frame('batch-before-input'))
            p.action('repeat' if repeated else 'confirm');p.wait_for('result')
        elif n==3:
            p.one('result' if repeated else 'confirmation',p.frame('batch-before-input'))
            p.action('repeat' if repeated else 'confirm');p.wait_page('result')
        elif n==4:p.action('sweep');p.wait_page('result');p.phase='result'
        elif n==5:
            p.action('confirm');self.wait_bond_result();p.phase='result'
        elif n==7:
            p.click('Confirm','mod_01_07/confirm_button.png',(665,415,160,85),(40,20,-80,-40))
            p.wait_page('Result','mod_01_07/result_title.png',(530,60,220,85));p.phase='result'
        else:
            if p.phase != 'confirmation':
                raise RuntimeError('law_batch_new_confirmation_required')
            image=self.law_confirmation()
            target=p.template('confirm',image,(665,415,160,85))
            p.inspector.click(target.box,'BatchConfirmOnce');p.wait_anchor('result',(520,60,240,85));p.phase='result'
        self.ticket_used=self.ticket_before is not None

    def input_operation(self,repeated):
        return 'repeat' if repeated and self.n in (1,2,3) else 'confirm'

    def wait_bond_result(self):
        from shared.refill import interrupt_batch_wait_on_refill
        p=self.p;deadline=time.monotonic()+p.nav.config['state_timeout_seconds']
        while time.monotonic()<deadline:
            image=p.frame('batch-wait-result')
            try:
                p.match('result',image,(500,55,260,100));return
            except Exception:
                interrupt_batch_wait_on_refill(p, 5, image)
                time.sleep(p.nav.config['poll_seconds'])
        raise RuntimeError('bond_batch_result_timeout')

    def resume(self,repeated):
        recovery=self.refill_recovery
        if recovery is None or not recovery.ready:
            raise RuntimeError('refill_recovery_not_ready_no_retry')
        if (recovery.operation not in ('confirm','repeat')
                or self.input_operation(repeated) != recovery.operation
                or self.actual!=recovery.stage or self.level!=recovery.level
                or recovery.journal.pending!=recovery.reservation
                or recovery.journal.seen!=recovery.completed
                or recovery.journal.attempts-recovery.journal.blocked!=recovery.completed+1):
            raise RuntimeError('refill_recovery_attempt_changed_no_retry')
        self.sweep(False)

    def finish(self,blocked=False):
        p,n=self.p,self.n;values=[]
        for _ in range(2):
            if n==1:value=fraction(p.text('result_reward',p.frame('batch-final-reward')))
            elif n==2:value=fraction(p.text('reward',p.frame('batch-final-reward')))
            elif n==3:value=fraction(p.text('result_reward' if p.phase=='result' else 'confirmation_reward',p.frame('batch-final-reward')))
            elif n==4:value=dict(remaining=p.snapshot('result' if not blocked else p.phase),total=None)
            elif n==5:value=dict(remaining=p.reward(p.frame('batch-final-reward'),(500,0,225,52),'result_reward'),total=None)
            elif n==7:
                value=self.temple_reward()
            else:
                image=p.inspector.frame('batch-final-reward')
                remaining,total=p.inspector.fraction(image,(770,0,65,50),'BatchDailyReward')
                value=dict(remaining=remaining,total=total)
            values.append(value)
        if values[0]!=values[1] or values[-1]['total']!=self.total:
            raise RuntimeError('batch_final_reward_unreadable_or_changed')
        return values[-1]

    def observe_reward(self):
        """Read the game's current daily reward after an unclear input result.

        Page recognition chooses only navigation; the reward decides progress.
        This is not a per-sweep stamina/delta check or a historical receipt.
        """
        from shared.refill import CommonStaminaUI
        from .refill_recovery import classify_landing
        p,n=self.p,self.n;ui=CommonStaminaUI(p.nav,n,inventory_only=True)
        image=ui.frame('current-reward-location')
        recognize=getattr(p.nav,'recognize',None)
        if recognize and recognize(image)=='secret':
            if n==7:
                previous=self.context.pop('previous_reward',None)
                try:return self.start()  # the reviewed card entry exposes 0/1 or 1/1
                finally:
                    if previous is not None:self.context['previous_reward']=previous
            values=[]
            for _ in range(2):
                if n==1:value=fraction(p.read_list_reward())
                elif n in (2,3):
                    reward=p.list_reward();value=dict(remaining=reward.remaining,total=reward.total)
                elif n in (4,5):value=dict(remaining=p.list_reward(),total=None)
                else:value=dict(remaining=p.read_list_reward(),total=p.total)
                values.append(value)
            if values[0]!=values[1]:raise RuntimeError('current_daily_reward_unstable')
            self.entered=False;p.phase='secret';self.refill_recovery=None
            return values[-1]
        values=[];landings=[]
        for _ in range(2):
            image=ui.frame('current-daily-reward')
            landing=classify_landing(ui,p.profile,image,allow_result=True)
            landings.append(landing)
            if n==1:value=fraction(p.text('result_reward',image))
            elif n==2:value=fraction(p.text('reward',image))
            elif n==3:value=fraction(p.text('trial_reward',image))
            elif n==4:
                from modules.mod_01_04.engine import parse_reward
                text=p.text('result_reward' if landing=='result' else 'treasure_reward',image)
                value=dict(remaining=parse_reward(str(p.profile.get('reward_aliases',{}).get(text,text)),
                                                  p.profile['reward_max']),total=None)
            elif n==5:value=dict(remaining=p.reward(image,(500,0,225,52),'result_reward'),total=None)
            elif n==7:value=self.temple_reward()
            else:
                remaining,total=p.inspector.fraction(image,(770,0,65,50),'CurrentDailyReward')
                value=dict(remaining=remaining,total=total)
            values.append(value)
        if values[0]!=values[1] or landings[0]!=landings[1]:
            raise RuntimeError('current_daily_reward_unstable')
        phase={'stage':{1:'gym',2:'training',3:'trial',4:'treasure',5:'land',7:'temple',8:'stage'}[n],
               'menu': 'sweep_menu' if n in (1,2) else 'menu',
               'confirmation':'confirm' if n in (5,7) else 'confirmation','result':'result'}[landings[-1]]
        p.phase=phase;self.refill_recovery=None
        p.nav.record('current_daily_reward_observed',reward=values[-1],landing=landings[-1],evidence=ui.proof)
        return values[-1]

    def temple_reward(self):
        from maa.pipeline import JOCR
        import cv2
        self.observation_seq+=1
        p=self.p;image=capture(p.nav, f'batch-temple-daily-reward-{self.observation_seq}')
        crop=derived(self.p.nav, cv2.resize(image[0:55,640:745],(315,165)), image, (640, 0, (745)-(640), (55)-(0)))
        detail=p.nav.wait(p.nav.tasker.post_recognition('OCR',JOCR(roi=(0,0,315,165),threshold=.2),crop),
                          'MOD_01_07_BatchDailyReward').get()
        rec=detail.nodes[0].recognition if detail and detail.nodes else None
        hits=list(rec.filtered_results) if rec and rec.hit else []
        if len(hits)!=1:raise RuntimeError('temple_daily_reward_unreadable')
        return fraction(hits[0].text)

    def progress(self,done,total):
        self.p.nav.record('module_progress',task_id=self.task.task_id,batch_done=done,batch_planned=total,
                          message='本批扫荡动作已执行，等待批次结束检测每日奖励')

    def verify_tickets(self):
        # Latest user rule explicitly removes ticket consumption accounting.
        return

    def recover_menu(self,journal,remaining,operation='prepare'):
        # Treasure's dedicated pre-sweep check opens and settles its own menu.
        # An exception there must not initiate a second hamburger use.
        if self.n == 4 and operation == 'prepare':
            return False
        from shared.refill import CommonStaminaUI
        from shared.stamina import StaminaService,RefillError
        from .refill_recovery import RefillRecovery,classify_landing
        self.refill_recovery=None
        ui=CommonStaminaUI(self.p.nav,self.n,inventory_only=True,module_profile=self.p.profile);image=ui.frame('unknown-state-menu-check')
        rec=ui.recognition('stamina_title',image)
        if not rec or not rec.hit:return False
        # These anchors establish the hamburger menu rather than a currency
        # purchase prompt. Inventory/gain verification stays in StaminaService.
        ui.menu.require_menu(image)
        if operation not in ('prepare','prepare_next','confirm','repeat'):
            raise RuntimeError('refill_interrupted_operation_invalid')
        if journal.pending is not None:
            reservation=journal.rows[journal.pending]
            if (remaining!=reservation['count']-journal.seen or reservation['target']!=dict(stage=self.actual,level=self.level)):
                raise RuntimeError('refill_batch_target_or_remaining_changed')
        if operation in ('confirm','repeat'):
            if journal.pending is None:raise RuntimeError('refill_blocked_attempt_missing')
            journal.blocked_menu(ui.proof)
        refill=self.context.get('refill')
        if refill is None or not refill.enabled:
            ui.menu.close_stamina_menu()
            raise ResourceBlocked('insufficient_stamina_no_refill')
        refill.journal.require_reconciled()
        try:
            StaminaService(refill.journal,True).replenish(ui.menu,
                dict(task_id=self.task.task_id,stage=self.actual,path='observed_hamburger_menu',remaining=remaining),
                self.cost,1,requested=True)
        except RefillError as error:
            if str(error) not in ('hamburger_inventory_empty','hamburger_daily_limit_reached'):raise
            ui.menu.close_stamina_menu()
            raise ResourceBlocked(str(error)) from error
        # StaminaService has verified inventory and closed the menu. Classify
        # its actual landing twice; dismissed_blessing alone cannot select an
        # action, and stale port.phase/repeated flags are not observations.
        refill.journal.require_reconciled()
        landing=classify_landing(ui,self.p.profile,ui.menu.closed_frame)
        if classify_landing(ui,self.p.profile,ui.frame('recovery-landing-check'))!=landing:
            raise RuntimeError('refill_landing_unstable_no_retry')
        verified=refill.journal.rows[-1]
        if verified['event']!='verified':raise RuntimeError('refill_inventory_verification_missing')
        # Until reserve() starts this batch, seen may still describe a closed batch.
        completed = journal.seen if journal.pending is not None else 0
        self.refill_recovery=RefillRecovery(journal,journal.pending,completed,remaining,operation,
            self.actual,self.level,landing,verified['reservation'])
        self.p.nav.record('batch_refill_recovery',operation=operation,landing=landing,
            completed=completed,remaining=remaining,batch_reservation=journal.pending,
            hamburger_reservation=verified['reservation'],stage=self.actual,level=self.level,
            evidence=ui.menu.closed_evidence)
        return True

    def exit(self):
        if self.n==7 and self.entered:
            p=self.p
            if p.phase=='menu':
                from modules.mod_01_07.maa_port import _match_one
                image=capture(p.nav, 'batch-temple-menu-close-before')
                _match_one(p.nav,image,'mod_01_07/menu_title.png',(680,340,280,80),.95,'BatchCloseMenu')
                p.nav.wait(p.nav.controller.post_press_key(4),'BatchTempleCloseMenu')
                end=time.monotonic()+p.nav.config['state_timeout_seconds'];stable=0
                while time.monotonic()<end:
                    image=capture(p.nav, 'batch-temple-menu-close-check')
                    try:_match_one(p.nav,image,'mod_01_07/menu_title.png',(680,340,280,80),.95,'BatchMenuStillOpen')
                    except Exception:
                        _match_one(p.nav,image,'mod_01_07/temple_title.png',(960,0,320,95),.92,'BatchTempleAfterMenu')
                        stable+=1
                        if stable>=2:break
                    else:stable=0
                    time.sleep(.3)
                if stable<2:raise RuntimeError('temple_menu_did_not_close')
                p.phase='temple'
            if p.phase=='result':
                p.click('ResultCancel','mod_01_07/result_cancel.png',(455,535,155,85),(40,15,-80,-30))
                p.wait_page('Temple','mod_01_07/temple_title.png',(960,0,320,95),.92)
            p.click('Back','mod_01_07/temple_back.png',(0,0,155,80),(30,15,-60,-30))
            p.nav.stable_state('secret');p.phase='secret';p.verify_list();return
        if self.entered:
            self.p.return_to_list()
            # All three return paths end by calling their own verify_list().
            if self.n in (1, 2, 3):
                return
        self.p.verify_list()
