"""MaaFramework-only arena recognition and input; no external OCR or ADB."""
import hashlib
import json
import re
import time
from pathlib import Path

from maa.pipeline import JOCR
from runner.clients import is_windows_client
from .engine import ArenaError, plus_three_button


# Coordinates on the 1280x720 arena page, including both chest variants.
TICKET_NOTICE_ROI = (420, 310, 450, 90)
RESULT_PROMPT_ROI = (940, 620, 340, 100)
SETTLEMENT_TITLE_ROI = (480, 125, 330, 110)


def validate_profile(profile, root):
    if profile.get('task_id') != 'MOD-05' or profile.get('operation') != 'arena_quick':
        raise ArenaError('arena_profile_mismatch')
    if not 0 < profile['wait_seconds'] <= 60 or not 1 <= profile['max_back_clicks'] <= 12:
        raise ArenaError('arena_timing_invalid')
    index = json.loads((Path(root)/'modules/mod_05/assets.json').read_text(encoding='utf8'))
    for asset in index['assets']:
        path = Path(root)/asset['path']
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != asset['sha256']:
            raise ArenaError('arena_asset_missing_or_changed:'+asset['name'])
    for spec in profile['templates'].values():
        if not (Path(root)/'resource/image'/spec['template']).is_file():
            raise ArenaError('arena_template_missing')


class MaaArenaPort:
    def __init__(self, nav, profile):
        self.nav, self.p = nav, profile

    def check_stop(self):
        self.nav.check_stop()

    def record(self, event, **data):
        from runner.storage import append_event
        append_event(self.nav.output/'arena-events.jsonl', event, **data)
        self.nav.record('arena_'+event, **data)
        if event in ('quick_input_attempt', 'ticket_notice_verified', 'quick_result_seen', 'finished'):
            self.nav.evidence_store.checkpoint('MOD05:'+event, count=1)

    def capture(self, label):
        return self.nav.capture('MOD05-'+label)

    def hits(self, image, name):
        spec = self.p['templates'][name]
        return [tuple(h.box) for h in self.nav.template_hits(image, spec['template'], spec['roi'], spec['threshold'])]

    def one(self, image, name):
        hits = self.hits(image, name)
        return hits[0] if len(hits) == 1 else None

    def ocr(self, image, roi=(0, 0, 1280, 720)):
        detail = self.nav.wait(self.nav.tasker.post_recognition('OCR', JOCR(
            roi=tuple(roi), expected=['.*'], threshold=.5), image), 'MOD05-OCR').get()
        reco = detail.nodes[0].recognition if detail and detail.nodes else None
        return [(h.text.replace(' ', ''), tuple(h.box)) for h in reco.filtered_results] if reco and reco.hit else []

    def pause(self, seconds):
        end = time.monotonic()+seconds
        while time.monotonic() < end:
            self.check_stop()
            time.sleep(min(.05, max(0, end-time.monotonic())))

    def click(self, box, label, before_input=None):
        self.check_stop()
        x, y, w, h = box
        if not (0 <= x < x+w <= 1280 and 0 <= y < y+h <= 720):
            raise ArenaError('invalid_click_box')
        if before_input:
            before_input()
        self.nav.wait(self.nav.controller.post_click(x+w//2, y+h//2), 'MOD05-'+label)
        # Do not sleep here: insufficient-ticket text is transient.

    def wait_for(self, label, probe):
        end = time.monotonic()+self.p['wait_seconds']
        poll = self.p['poll_seconds']
        if is_windows_client(self.nav):
            poll = min(poll, .12)
        while time.monotonic() < end:
            self.check_stop()
            result = probe(self.capture(label))
            if result:
                return result
            self.pause(poll)
        raise ArenaError(label+'_timeout')

    def menu(self, image):
        return self.one(image, 'quick')

    def list_page(self, image):
        if self.menu(image) or not self.list_anchors(image):
            return False
        # Normalized template matching can still see the dimmed list beneath
        # a chest. No list inputs while any continuation overlay is present.
        return not self.chest(image) and not self.result_prompts(image)

    def list_anchors(self, image):
        return self.one(image, 'list_title') and self.hits(image, 'challenge')

    def result_prompts(self, image):
        return [box for text, box in self.ocr(image, RESULT_PROMPT_ROI)
                if any(re.fullmatch(p, text) for p in self.p['result_prompts'])]

    def chest(self, image):
        return self.one(image, 'chest') or self.one(image, 'chest_closed')

    def outcome(self, image, *, check_notice=True, allow_list=False):
        # Sample the transient notice first, even if the quick menu is visible.
        if check_notice:
            if any(text == '没有足够的竞技场门票' for text, _ in self.ocr(image, TICKET_NOTICE_ROI)):
                return 'insufficient', None
        if self.menu(image):
            return None
        title = is_windows_client(self.nav) and self.one(image, 'windows_settlement_title')
        if title and check_notice:
            # Read-only outcome after a quick battle. Dismissal separately
            # verifies the unique continuation text on a new frame.
            prompt = self.one(image, 'windows_continue')
            if prompt:
                return 'settlement', prompt
        prompts = self.result_prompts(image)
        if allow_list and not prompts and not self.chest(image) and self.list_anchors(image):
            return 'list', None
        if len(prompts) != 1:
            return None
        # The real settlement also contains a section named 获得奖励.
        # Its specific title must win over that generic chest candidate.
        if title or any(text in self.p['settlement_titles'] for text, _ in self.ocr(image, SETTLEMENT_TITLE_ROI)):
            return 'settlement', prompts[0]
        if self.chest(image):
            return 'chest', prompts[0]
        return None

    def return_main(self):
        for step in range(self.p['max_back_clicks']+1):
            image = self.capture('return-main')
            # Inspect foreground layers before recognizing the dimmed home.
            outcome = self.outcome(image, check_notice=False)
            if outcome and outcome[0] in ('settlement', 'chest'):
                box = outcome[1]
            elif self.menu(image):
                box = self.p['menu_dismiss_box']
            elif self.one(image, 'mode'):
                box = self.p['modes_dismiss_box']
            else:
                state = self.nav.recognize(image)
                if state in ('home', 'world'):
                    self.record('main_verified', state=state)
                    return state
                box = self.one(image, 'back')
            if step == self.p['max_back_clicks']:
                break
            if box:
                self.click(box, 'return')
            self.pause(.7)
        raise ArenaError('return_main_unverified')

    def enter_list(self):
        image = self.capture('entry')
        state = self.nav.recognize(image)
        if state not in ('home', 'world') or self.one(image, 'mode'):
            raise ArenaError('main_changed_before_entry')
        box = self.one(image, 'entry_'+state)
        if box is None:
            raise ArenaError('arena_entry_missing')
        self.click(box, 'entry')
        box = self.wait_for('mode', lambda image: self.one(image, 'mode'))
        self.click(box, 'ordinary-mode')
        self.wait_for('challenge-list', self.list_page)

    def target_button(self):
        image = self.capture('target')
        if not self.list_page(image):
            raise ArenaError('challenge_list_changed')
        return plus_three_button(self.ocr(image, self.p['target_roi']), self.hits(image, 'challenge'))

    def open_target(self):
        self.click(self.target_button(), 'plus-three-challenge')
        self.wait_for('quick-menu', self.menu)

    def quick_battle(self, before_input):
        image = self.capture('before-quick')
        box = self.menu(image)
        if not box:
            raise ArenaError('quick_button_missing')
        self.click(box, 'quick', before_input)
        return self.wait_for('quick-outcome', self.outcome)[0]

    def close_menu(self):
        image = self.capture('close-menu')
        if not self.menu(image):
            raise ArenaError('quick_menu_changed')
        self.click(self.p['menu_dismiss_box'], 'left-gray')
        self.wait_for('list-after-gray', self.list_page)

    def close_results(self, initial):
        chests = 0
        windows = is_windows_client(self.nav)
        last_panel = None
        repeat_after = 0
        def confirmed_list():
            # The list can show briefly between the settlement, the closed
            # chest and its contents. Keep the entire observation window.
            self.pause(max(.4, repeat_after + .4 - time.monotonic()))
            return self.list_page(self.capture('list-confirm'))

        def panel_or_list(image):
            current = self.outcome(image, check_notice=False, allow_list=True)
            if current and current[0] == last_panel and time.monotonic() < repeat_after:
                return None
            if current and current[0] == 'list' and not confirmed_list():
                return None
            return current

        # The limit counts actual dismissals only. Transient list frames
        # remain within the same bounded wait, never consuming an input slot.
        for _ in range(self.p['max_result_panels']):
            state, box = self.wait_for('result-or-list', panel_or_list)
            if state == 'list':
                return chests
            self.click(box, 'dismiss-'+state)
            chests = max(chests, int(state == 'chest'))
            if windows:
                last_panel = state
                repeat_after = time.monotonic() + .7
            else:
                self.pause(.7)
        # Final dismissal may have used the last allowed panel.
        self.wait_for('list-after-results', lambda image: self.list_page(image) and confirmed_list())
        return chests
