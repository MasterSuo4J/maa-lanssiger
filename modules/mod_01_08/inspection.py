"""Reusable MaaFramework-only law-stage selection and non-consuming evidence."""
from shared.evidence import capture, reference, checkpoint, protect, keep_recent, derived
import re
import time
import cv2
from maa.pipeline import JOCR, JTemplateMatch
from .engine import PathFailure
from .recognition import STAGE_SWIPE, STAGE_RESET, raw_ocr
from .zero_path import _card, _reward, run_zero_path, visible_card
from runner.clients import is_windows_client


def canonical(text):
    text = re.sub(r'\s+', '', text)
    return {'律定·迅捷之整':'律定·迅捷之鍪'}.get(text,text)


class LawInspector:
    def __init__(self, nav, profile):
        self.nav, self.profile = nav, profile
        self.sequence, self.proof = 0, None

    def frame(self, label):
        self.sequence += 1
        name = f'{self.sequence:03d}-{label}'
        image = capture(self.nav, name)
        self.proof = reference(self.nav, image)
        return image

    def ocr(self, image, roi, label):
        rows = raw_ocr(self.nav,image,roi,label)
        self.nav.record('law_ocr', label=label, rows=rows, evidence=self.proof)
        return rows

    def page(self, image):
        rows = self.ocr(image,(1050,0,230,70),'PageTitle')
        if sum(canonical(r['text']) == '律定之途' for r in rows) != 1:
            raise PathFailure('law_page_unverified_no_input')

    def click(self, box, label):
        self.nav.check_stop()
        if 'Confirm' in label:
            checkpoint(self.nav, 'before_law_confirmation')
        self.nav.verify_environment()
        x,y,w,h=box
        self.nav.record('law_input', label=label, box=box, evidence=self.proof)
        self.nav.wait(self.nav.controller.post_click(x+w//2,y+h//2),'MOD_01_08_'+label)
        time.sleep(.6)

    def enter(self, verified_reward=None):
        if verified_reward is None:
            verified_reward = run_zero_path(self.nav)
        if is_windows_client(self.nav):
            image,card=visible_card(self.nav,self.frame,'before-enter')
        else:
            image=self.frame('before-enter')
            card=_card(self.nav,image)
        if card is None:
            raise PathFailure('law_card_changed_no_input')
        if _reward(self.nav, image, card) != verified_reward:
            raise PathFailure('law_list_reward_changed_before_entry')
        self.click(card.box,'Enter')
        stable=0
        end=time.monotonic()+self.nav.config['state_timeout_seconds']
        while time.monotonic()<end:
            try:
                self.page(self.frame('page'))
                stable+=1
                if stable>=2:
                    return verified_reward
            except PathFailure:
                stable=0
            time.sleep(.3)
        raise PathFailure('law_page_timeout')

    def fraction(self, image, roi, label, allow_overflow=False):
        x,y,w,h=roi
        crop=derived(self.nav, cv2.resize(image[y:y+h,x:x+w],(w*3,h*3)), image, (x, y, (x + w)-(x), (y + h)-(y)))
        rows=self.ocr(crop,(0,0,w*3,h*3),label)
        values=[re.fullmatch(r'(\d+)\s*/\s*(\d+)',r['text'].strip()) for r in rows]
        values=[tuple(map(int,m.groups())) for m in values if m]
        if len(values)!=1 or values[0][0]<0 or (not allow_overflow and values[0][0]>values[0][1]) or values[0][1]<1:
            raise PathFailure(label+'_unreadable')
        return values[0]

    def swipe(self, points):
        self.page(self.frame('pre-scroll'))
        self.nav.verify_environment()
        self.nav.wait(self.nav.controller.post_swipe(*points),'MOD_01_08_StageScroll')
        time.sleep(.4)

    def visible(self, image):
        self.page(image)
        rows=self.ocr(image,(0,75,445,645),'StageList')
        names={v['name'] for v in self.profile['stage_catalog']}
        found=[]
        for row in rows:
            name=canonical(row['text'])
            if name not in names or not 85 <= row['box'][1] <= 640:
                continue
            y=row['box'][1]
            related=[r['text'] for r in rows if y <= r['box'][1] <= y+65]
            unavailable=any(any(s in text for s in ('未开放','未开启','未解锁','尚未')) for text in related)
            timed=any('剩余时间' in text for text in related)
            found.append(dict(name=name, box=row['box'], available=timed and not unavailable,
                              availability='today_not_open' if unavailable else 'open' if timed else 'unknown',
                              evidence=self.proof, raw=related))
        return found

    def locate(self, stage, reset=False):
        if reset:
            for _ in range(3):
                self.swipe(STAGE_RESET)
        for i in range(8):
            rows=self.visible(self.frame('stage-search'))
            hits=[row for row in rows if row['name']==stage]
            if len(hits)==1:
                return hits[0]
            if len(hits)>1:
                raise PathFailure('stage_ambiguous_no_input')
            if i<7:
                self.swipe(STAGE_SWIPE)
        raise PathFailure('stage_not_visible_after_bounded_search')

    def select(self, stage, reset=False):
        row=self.locate(stage,reset)
        if not row['available']:
            return row
        # Fresh, unique, still-open row immediately before selection.
        current=[r for r in self.visible(self.frame('before-select')) if r['name']==stage and r['available']]
        if len(current)!=1:
            raise PathFailure('stage_changed_before_selection')
        self.click(current[0]['box'],'SelectStage')
        return self.observe_current(stage)

    def observe_current(self, expected=None):
        """Bind the right-hand target without selecting or scrolling any row."""
        observations=[]
        bound = expected
        for _ in range(2):
            image=self.frame('observed-current-stage')
            self.page(image)
            right=self.ocr(image,(450,75,740,630),'TargetRows')
            headers=[r for r in right if canonical(r['text']).startswith('律定·') and r['box'][1]<125]
            if len(headers)!=1:
                raise PathFailure('current_stage_header_missing_or_ambiguous')
            actual=canonical(headers[0]['text'])
            if bound is None:
                bound=actual
            if actual != bound:
                raise PathFailure('selected_stage_header_mismatch')
            levels=[r for r in right if re.search(r'\b[Ll][Vv][.．]?\s*75\b',r['text']) and r['box'][0]>600]
            if len(levels)!=1:
                raise PathFailure('target_lv75_missing_or_ambiguous')
            level=levels[0]
            ly=level['box'][1]
            detail=self.nav.wait(self.nav.tasker.post_recognition('TemplateMatch',JTemplateMatch(
                template=['mod_01_08/lv75_blue.png'],roi=(915,max(75,ly-30),90,85),threshold=[.95]),image),'MOD_01_08_BlueAssociation').get()
            rec=detail.nodes[0].recognition if detail and detail.nodes else None
            balls=list(rec.filtered_results) if rec and rec.hit else []
            costs=[r for r in right if re.fullmatch(r'20',r['text'].strip()) and r['box'][0]>1030 and abs(r['box'][1]-ly)<30]
            if len(balls)!=1 or len(costs)!=1 or abs(balls[0].box[1]-ly)>35:
                raise PathFailure('lv75_ball_or_cost_association_unverified')
            observations.append(dict(level=75,cost=20,level_box=level['box'],ball_box=list(balls[0].box),
                                     cost_box=costs[0]['box'],evidence=self.proof))
        return dict(name=bound,level=75,cost=20,observations=observations,material_verified=True,
                    consumption_verified=False,available=True)

    def return_to_list(self):
        self.page(self.frame('before-return'))
        self.nav.verify_environment()
        self.nav.wait(self.nav.controller.post_press_key(4),'MOD_01_08_Return')
        self.nav.stable_state('secret')
        self.frame('final-secret')
