"""MaaFramework-only common refill UI at verified module checkpoints."""
from shared.evidence import capture, reference, checkpoint, protect, keep_recent, derived
import json
import re
import cv2
from maa.pipeline import JOCR,JTemplateMatch
from navigation import ROOT
from runner.clients import WINDOWS_DEVICE_ID
from .stamina import RefillError,StaminaService
from .maa_stamina import MaaStaminaPort
from .refill_journal import RefillJournal


class CommonStaminaUI:
    def __init__(self,nav,number,inventory_only=False,module_profile=None):
        self.nav,self.number,self.sequence=nav,number,0
        self.inventory_only=inventory_only
        self.module_profile=module_profile
        self.proof=None
        self.profile=dict(selectors=dict(available_stamina=dict(recognition='OCR',
            roi=[915,0,115,50] if number==8 else [815,0,135,50],scale=3,threshold=.8)),
            actions={},available_stamina_pattern=r'(\d+)/150')
        # Apply the sampled module context last; temple and law headers have
        # different positions. Never overwrite their menu-action ROI here.
        self.menu=MaaStaminaPort(self)

    def guard(self):
        self.nav.check_stop()

    def frame(self,label):
        self.sequence+=1
        stem=f'refill-{self.sequence:03d}-{label}'
        image = capture(self.nav, stem)
        self.proof = reference(self.nav, image)
        return image

    def recognition(self,key,image):
        spec=dict(self.profile['selectors'][key])
        kind=spec.pop('recognition')
        scale=spec.pop('scale',1)
        if scale!=1:
            x,y,w,h=spec['roi']
            image=derived(self.nav, cv2.resize(image[y:y+h,x:x+w],(w*scale,h*scale)), image, (x, y, (x + w)-(x), (y + h)-(y)))
            spec['roi']=[0,0,w*scale,h*scale]
        params=JOCR(**spec) if kind=='OCR' else JTemplateMatch(**spec)
        detail=self.nav.wait(self.nav.tasker.post_recognition(kind,params,image),'SHARED_STAMINA_'+key).get()
        rec=detail.nodes[0].recognition if detail and detail.nodes else None
        self.nav.record('shared_refill_recognition',key=key,detail=rec.raw_detail if rec else None,
                        hit_count=len(rec.filtered_results) if rec and rec.hit else 0,evidence=self.proof)
        return rec

    def require(self,key,image=None):
        rec=self.recognition(key,self.frame(key) if image is None else image)
        hits=list(rec.filtered_results) if rec and rec.hit else []
        if not hits:
            raise RefillError('shared_refill_recognition_missing: '+key)
        if len(hits)!=1:
            raise RefillError('shared_refill_recognition_ambiguous: '+key)
        return hits[0]

    def text(self,key,image):
        return self.require(key,image).text.strip()

    def read_stamina(self):
        values=[]
        for _ in range(2):
            text=self.text('available_stamina',self.frame('header'))
            match=re.fullmatch(self.profile['available_stamina_pattern'],text)
            if not match:
                raise RefillError('shared_stamina_header_unreadable')
            values.append(int(match[1]))
        if values[0]!=values[1]:
            raise RefillError('shared_stamina_header_unstable')
        return values[0]

    def action(self,key):
        self.guard()
        self.nav.verify_environment()
        entry,node='SHARED_STAMINA_Entry','SHARED_STAMINA_'+key
        pipeline={entry:dict(next=[node],timeout=3000,pre_delay=0,post_delay=0),node:dict(**self.profile['actions'][key],next=[],post_delay=800)}
        expected = node
        if key == 'use_one_hamburger' and getattr(self.nav, 'config', {}).get('address') == WINDOWS_DEVICE_ID:
            # Only observe after item use. The stamina plus has two valid
            # outcomes (dismiss a blessing or open inventory) handled below.
            expected = node + '_Visible'
            pipeline[node].update(next=[expected], post_delay=0, timeout=3000, rate_limit=60)
            pipeline[expected] = dict(self.profile['selectors']['hamburger_gain_item'], next=[],
                                      action='DoNothing', pre_delay=0, post_delay=0)
        elif key == 'use_one_hamburger':
            # The Android port now observes the actual gain animation. End
            # the click node here so no observation can dispatch it again.
            pipeline[node]['post_delay'] = 0
        self.nav.record('shared_refill_action',action=key)
        detail=self.nav.wait(self.nav.tasker.post_task(entry,pipeline),key).get()
        self.nav.record('shared_refill_action_detail',action=key,nodes=[dict(name=n.name,action=str(n.action),completed=n.completed) for n in detail.nodes] if detail else [])
        if not detail or not any(item.name==expected and item.completed for item in detail.nodes):
            raise RefillError('shared_refill_action_unverified: '+key)

    def open(self):
        self.action('open_stamina_menu')
        self.menu.require_menu(self.frame('opened-menu'))

    def reopen_after_gain(self,image):
        # A click on the plus can dismiss a foreground blessing instead of
        # opening stamina. Classify the actual page, for every module, before
        # choosing either action. This method never repeats hamburger use.
        from .refill_context import classify_landing
        profile=self.module_profile
        if profile is None:
            profile=json.loads((ROOT/f'modules/mod_01_{self.number:02d}/profile.json').read_text(encoding='utf8'))
        if self.stamina_menu_visible(image):
            return
        sampled='refill_blessing' in self.profile['selectors']
        if sampled:
            self.require('refill_underlay',image)
            rec=self.recognition('refill_blessing',image)
            if rec.hit:self.require('refill_blessing',image)
        landing=classify_landing(self,profile,image)
        self.nav.record('refill_reopen_state',state=landing,evidence=self.proof)
        if landing=='menu':
            # Existing 05/07 recipes keep their sampled dismissal point; other
            # modules use their own recognized plus, outside the blessing.
            self.action('dismiss_refill_blessing' if sampled else 'open_stamina_menu')
            image=self.frame('blessing-dismissed')
            if self.stamina_menu_visible(image):
                self.nav.record('refill_reopen_state',state='stamina',evidence=self.proof)
                return
            if sampled:
                self.require('refill_underlay',image)
            landing=classify_landing(self,profile,image)
            if landing=='menu':
                raise RefillError('refill_blessing_not_dismissed_no_retry')
            self.menu.dismissed_blessing=True
            self.nav.record('refill_reopen_state',state=landing,evidence=self.proof)
        if landing!='stage':
            raise RefillError('refill_reopen_unexpected_page: '+landing)
        if sampled:
            self.require('refill_target_row',image)
            self.require('refill_stamina_plus',image)
        self.action('open_stamina_menu')
        self.menu.require_menu(self.frame('reopened-menu'))
        self.nav.record('refill_reopen_state',state='stamina',evidence=self.proof)

    def stamina_menu_visible(self,image):
        rec=self.recognition('stamina_title',image)
        if rec and rec.hit:
            # A title alone is not a usable menu (or a license to use an item).
            self.menu.require_menu(image)
            return True
        return False


def interrupt_batch_wait_on_refill(port, number, image):
    """Let the batch recovery path recheck a complete menu on a fresh frame."""
    if port.profile.get('reward_check_mode') != 'batch':
        return
    ui = CommonStaminaUI(port.nav, number, inventory_only=True, module_profile=port.profile)
    ui.proof = reference(port.nav, image)
    try:
        visible = ui.stamina_menu_visible(image)
    except RefillError:
        # A partial or ambiguous menu can appear during a transition.
        return
    if visible:
        raise RefillError('batch_wait_interrupted_by_stamina_menu')


class QueueRefill:
    def __init__(self,nav,policy,run_id,plan_hash,root=ROOT):
        self.nav,self.enabled=nav,policy.auto_refill
        self.quantity=policy.hamburgers_per_refill
        self.journal=RefillJournal(root/'runs/shared_stamina/consumption.jsonl',run_id,plan_hash)

    def requested_once(self,number,context):
        """Explicit operator-requested top-up; automatic checkpoints never call it."""
        if not self.enabled:
            raise RefillError('auto_refill_disabled')
        self.journal.require_reconciled()
        ui=CommonStaminaUI(self.nav,number)
        ui.open()
        return StaminaService(self.journal,True).replenish(ui.menu,context,0,self.quantity,requested=True)

    def ensure(self,number,required,context):
        if not self.enabled or required<=0:
            return False
        ui=CommonStaminaUI(self.nav,number)
        available=ui.read_stamina()
        changed=False
        # Required is bounded by this row's fresh reward and requested count.
        # Verified positive recovery bounds the number of refill batches.
        batches=(max(0,required-available)+49)//50
        for _ in range(batches):
            if available>=required:
                break
            self.journal.require_reconciled()
            ui.open()
            result=StaminaService(self.journal,True).replenish(ui.menu,context,required,self.quantity)
            available=result.stamina
            changed=True
            if ui.read_stamina()!=available:
                raise RefillError('stamina_after_close_changed')
        if available<required:
            raise RefillError('refill_did_not_establish_row_resources')
        return changed
