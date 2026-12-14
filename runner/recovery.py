"""Return a failed row to the daily list using observed, non-consuming exits.

No sweep, delegation, claim, refill, or journal reconciliation is performed.
The original row's result remains independent of this navigation receipt.
"""
from shared.evidence import capture, reference, checkpoint, protect, keep_recent, derived
import time

from shared.refill import CommonStaminaUI
from shared.refill_context import classify_landing, template
from .profiles import fixed_profile
from .storage import ROOT, read_json, atomic_json, now


def click_template(path, roi, threshold=.95):
    return dict(template(path,roi,threshold), action='Click')


class QueueRecovery:
    def __init__(self, nav, task_id, stopped):
        if task_id not in {f'MOD-01-{number:02}' for number in range(1, 10)}:
            raise ValueError('secret_recovery_requires_secret_module_id')
        self.nav,self.task_id,self.stopped=nav,task_id,stopped
        self.number=int(task_id[-2:]);self.sequence=0;self.evidence=[];self.actions=[]
        self.profile=fixed_profile(read_json(ROOT/f'modules/mod_01_{self.number:02}/profile.json'))
        self.ui=CommonStaminaUI(nav,self.number,inventory_only=True,module_profile=self.profile)

    def guard(self):
        if self.stopped.is_set():raise KeyboardInterrupt('user_stopped')
        self.nav.check_stop()

    def capture(self):
        self.guard();self.sequence+=1
        name=f'{self.sequence:03d}-queue-recovery'
        image=capture(self.nav, name)
        self.ui.proof=reference(self.nav, image);keep_recent(self.evidence,self.ui.proof)
        return image

    def hit(self, key, image):
        rec=self.ui.recognition(key,image)
        if rec is None:raise RuntimeError('queue_recovery_recognition_unavailable')
        hits=list(rec.filtered_results) if rec.hit else []
        if len(hits)>1:raise RuntimeError('queue_recovery_ambiguous: '+key)
        return hits[0] if hits else None

    def classify(self, image):
        # Recognize foreground resource dialogs before the page underneath.
        if self.hit('hamburger_gain_title',image):
            for key in ('hamburger_gain_item','hamburger_gain_amount'):self.ui.require(key,image)
            return dict(state='gain',spec=self.ui.profile['actions']['dismiss_hamburger_gain'])
        if self.hit('stamina_title',image):
            self.ui.menu.require_menu(image)
            return dict(state='stamina',spec=self.ui.profile['actions']['close_stamina_menu'])
        shell=self.nav.recognize(image)
        if shell in ('secret','home','world'):return dict(state=shell)
        n,p=self.number,self.profile
        if n==6:
            from modules.mod_01_06.maa_port import MaaTrialPort
            port=MaaTrialPort(self.nav,p,'queue-recovery');port.evidence=list(self.evidence)
            insufficient=port.insufficient_on(image)
            if insufficient:return dict(state='insufficient',box=list(insufficient))
            if port.result_on(image):
                return dict(state='result',box=p['result_dismiss_target'])
            # Cancellation does not submit the target text. Its ownership,
            # dialog corner and both buttons establish this known dialog even
            # when the target phrase was the recognition that failed.
            if all(port.box_on(image,key) for key in ('page_title','dialog_corner','confirm_button','cancel_button')):
                return dict(state='confirmation',box=list(port.box_on(image,'cancel_button')))
            if port.page_on(image):return dict(state='stage',box=list(port.box_on(image,'page_back')))
            return dict(state='unknown')
        if n==9:
            from modules.mod_01_09.maa_port import matches
            hits=[matches(self.nav,image,spec,'QueueReturn') for spec in p['page_anchors']]
            if any(len(h)>1 for h in hits):raise RuntimeError('queue_recovery_ambiguous: polar')
            if all(len(h)==1 for h in hits):return dict(state='stage',box=list(hits[1][0].box))
            return dict(state='unknown')
        try:state=classify_landing(self.ui,p,image,allow_result=True)
        except RuntimeError as error:
            if str(error)=='refill_landing_unknown_or_old_result_no_retry':return dict(state='unknown')
            raise
        return dict(state=state,**self.exit_action(state))

    def exit_action(self, state):
        n,p=self.number,self.profile
        if state=='stage':
            if n in (1,2,3,4):
                key={1:'gym_back',2:'training_back',3:'back',4:'back'}[n]
                return dict(spec=p['actions'][key])
            if n==5:return dict(spec=click_template(p['templates']['back'],[0,0,155,80]))
            if n==7:return dict(spec=click_template('mod_01_07/temple_back.png',[0,0,155,80]))
            if n==8:return dict(back=True)
        if state=='menu':
            if n in (2,3):return dict(spec=p['actions']['close_menu'])
            # Back closes the observed blessing layer; reclassify afterwards.
            return dict(back=True)
        if state=='confirmation':
            if n in (2,3):return dict(spec=p['actions']['cancel_confirmation'])
            return dict(back=True)
        if state=='result':
            if n in (1,2,3,4):return dict(spec=p['actions']['dismiss_result'])
            if n==5:return dict(spec=click_template(p['templates']['dismiss_result'],[435,520,200,110]))
            if n==7:return dict(spec=click_template('mod_01_07/result_cancel.png',[455,535,155,85]))
            if n==8:return dict(spec=click_template(p['production_templates']['dismiss'],[460,540,155,80]))
        raise RuntimeError('queue_recovery_no_exit: '+state)

    def stable(self):
        deadline=time.monotonic()+self.nav.config['state_timeout_seconds']
        previous=None;count=0
        while time.monotonic()<deadline:
            image=self.capture();current=self.classify(image)
            state=current['state'];count=count+1 if state==previous else 1;previous=state
            self.nav.record('queue_recovery_page',state=state,evidence=self.evidence[-1])
            if state!='unknown' and count>=2:return current
            time.sleep(self.nav.config['poll_seconds'])
        raise RuntimeError('queue_recovery_page_unreadable')

    def dispatch(self, action, image):
        self.guard()
        state=action['state']
        if state in ('home','world'):
            self.nav.ensure_state('secret');return
        if action.get('back'):
            self.nav.wait(self.nav.controller.post_press_key(4),'QueueRecoveryBack');return
        box=action.get('box')
        if box is None:
            spec=action['spec']
            self.ui.profile['selectors']['queue_exit']={k:v for k,v in spec.items()
                if k in ('recognition','template','roi','threshold')}
            hit=self.ui.require('queue_exit',image)
            box=spec.get('target',hit.box)
        x,y,w,h=box
        self.nav.wait(self.nav.controller.post_click(x+w//2,y+h//2),'QueueRecoveryExit')

    def run(self):
        report=dict(task_id=self.task_id,status='failed',reason=None,final_state='unknown',
                    actions=self.actions,evidence=str(self.nav.output),frames=self.evidence)
        try:
            for step in range(7):
                current=self.stable()
                if current['state']=='secret':
                    report.update(status='recovered',reason='daily_list_observed',final_state='secret');break
                if step==6:raise RuntimeError('queue_recovery_transition_limit')
                self.nav.verify_environment()
                image=self.capture();fresh=self.classify(image)
                if fresh['state']!=current['state']:raise RuntimeError('queue_recovery_page_changed_before_exit')
                self.actions.append(dict(state=fresh['state'],evidence=self.evidence[-1]))
                checkpoint(self.nav, 'before_recovery_exit')
                self.nav.record('queue_recovery_exit',**self.actions[-1])
                self.dispatch(fresh,image)
                time.sleep(.6)
        except Exception as error:report['reason']=f'{type(error).__name__}: {error}'
        finally:
            checkpoint(self.nav, 'recovery_final_state')
            if report['status'] != 'recovered' and hasattr(self.nav, 'save_failure'):
                self.nav.save_failure(report['reason'])
            report['observed_at']=now()
            atomic_json(self.nav.output/'recovery.json',report)
        return report
