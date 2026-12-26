"""World-event observations and input exclusively through the shared Maa session."""
import hashlib
import json
import re
import time
from pathlib import Path

from maa.pipeline import JOCR, JTemplateMatch
from runner.clients import is_windows_client

from .engine import WorldEventError, select_event


def validate_profile(profile, root):
    if profile.get('task_id') != 'MOD-02' or profile.get('operation') != 'world_event':
        raise WorldEventError('world_event_profile_mismatch')
    if not 0 < profile['wait_seconds'] <= 60 or not 0 < profile['poll_seconds'] <= 2:
        raise WorldEventError('world_event_timing_invalid')
    if not 1 <= profile['max_return_steps'] <= 8:
        raise WorldEventError('world_event_return_limit_invalid')
    index = json.loads((Path(root)/'modules/mod_02/assets.json').read_text(encoding='utf8'))
    for asset in index['assets']:
        path = Path(root)/asset['path']
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != asset['sha256']:
            raise WorldEventError('world_event_asset_missing_or_changed:'+asset['name'])
    for spec in profile['templates'].values():
        if not (Path(root)/'resource/image'/spec['template']).is_file():
            raise WorldEventError('world_event_template_missing')


class MaaWorldEventPort:
    def __init__(self, nav, profile):
        self.nav, self.p = nav, profile
        self._empty_notice = False

    def check_stop(self):
        self.nav.check_stop()

    def record(self, event, **data):
        from runner.storage import append_event
        append_event(self.nav.output/'world-event-events.jsonl', event, **data)
        self.nav.record('world_event_'+event, **data)
        if event in ('target_selected', 'empty_event_notice', 'no_sweep_button', 'sweep_input_attempt', 'reward_seen',
                     'resource_insufficient', 'finished', 'home_verified'):
            self.nav.evidence_store.checkpoint('MOD02:'+event, count=1)

    def capture(self, label):
        return self.nav.capture('MOD02-'+label)

    def hits(self, image, name):
        spec = self.p['templates'][name]
        detail = self.nav.wait(self.nav.tasker.post_recognition('TemplateMatch', JTemplateMatch(
            template=[spec['template']], roi=tuple(spec['roi']),
            threshold=[spec['threshold']], method=spec.get('method', 5)), image), 'MOD02-'+name).get()
        reco = detail.nodes[0].recognition if detail and detail.nodes else None
        return [tuple(int(v) for v in h.box) for h in reco.filtered_results] if reco and reco.hit else []

    def one(self, image, name):
        boxes = self.hits(image, name)
        return boxes[0] if len(boxes) == 1 else None

    def ocr(self, image, roi):
        detail = self.nav.wait(self.nav.tasker.post_recognition('OCR', JOCR(
            roi=tuple(roi), expected=['.*'], threshold=.5), image), 'MOD02-OCR').get()
        reco = detail.nodes[0].recognition if detail and detail.nodes else None
        return [(h.text.replace(' ', ''), tuple(int(v) for v in h.box))
                for h in reco.filtered_results] if reco and reco.hit else []

    def pause(self, seconds):
        end = time.monotonic()+seconds
        while time.monotonic() < end:
            self.check_stop()
            time.sleep(min(.05, max(0, end-time.monotonic())))

    def wait_for(self, label, probe):
        end = time.monotonic()+self.p['wait_seconds']
        while time.monotonic() < end:
            self.check_stop()
            result = probe(self.capture(label))
            if result:
                return result
            self.pause(self.p['poll_seconds'])
        raise WorldEventError(label+'_timeout')

    def click(self, box, label, before_input=None):
        self.check_stop()
        x, y, w, h = box
        if not (0 <= x < x+w <= 1280 and 0 <= y < y+h <= 720):
            raise WorldEventError('world_event_click_box_invalid')
        if before_input is not None:
            before_input()
        self.nav.wait(self.nav.controller.post_click(x+w//2, y+h//2), 'MOD02-'+label)

    def reward(self, image):
        titles = [box for text, box in self.ocr(image, self.p['result_roi'])
                  if text in self.p['result_titles']]
        return titles[0] if len(titles) == 1 else None

    def insufficient(self, image):
        # Reuse only recognition of the common modal, never its refill action.
        if self.one(image, 'stamina_title'):
            return 'stamina_menu'
        return self.resource_notice(image)

    def resource_notice(self, image):
        if any(re.fullmatch(pattern, text) for text, _ in self.ocr(image, self.p['notice_roi'])
               for pattern in self.p['insufficient_patterns']):
            return 'resource_notice'
        return None

    def stamina_obscures_drawer(self, image):
        return bool(self.hits(image, 'stamina_close') or self.hits(image, 'stamina_title'))

    def list_page(self, image):
        # A scrolling server notice can hide the stamina title while the
        # drawer behind the modal still scores almost perfectly.
        if not self.one(image, 'list_title'):
            return False
        if is_windows_client(self.nav):
            return not self.reward(image) and not self.insufficient(image)
        return not self.stamina_obscures_drawer(image) and not self.reward(image) and not self.resource_notice(image)

    def empty_notice(self, image):
        return any(text.rstrip('。.!！') == self.p['empty_event_text']
                   for text, _ in self.ocr(image, self.p['empty_notice_roi']))

    def enter_list(self):
        self._empty_notice = False
        image = self.capture('entry-state')
        if self.list_page(image):
            return 'list_open'
        self.nav.ensure_state('world')
        image = self.capture('before-entry')
        if self.nav.recognize(image) != 'world' or self.reward(image) or self.insufficient(image):
            raise WorldEventError('world_changed_before_events')
        box = self.one(image, 'entry')
        if box is None:
            raise WorldEventError('event_entry_missing')
        self.click(box, 'open-list')
        def opened(image):
            # The observed no-event branch is a brief toast, not an empty
            # drawer. Check its narrow ROI before slower full-page probes.
            if self.empty_notice(image):
                self._empty_notice = True
                self.record('empty_event_notice', text=self.p['empty_event_text'])
                return 'empty_event_notice'
            return 'list_open' if self.list_page(image) else None
        return self.wait_for('list-open', opened)

    def windows_target_hint(self, image):
        """One same-frame OCR pass can identify all visible named rows and notices."""
        if not self.one(image, 'list_title') or self.reward(image) or self.one(image, 'stamina_title'):
            return None
        nx, ny, nw, nh = self.p['names_roi']
        ax, ay, aw, ah = self.p['notice_roi']
        left, top = min(nx, ax), min(ny, ay)
        roi = (left, top, max(nx+nw, ax+aw)-left, max(ny+nh, ay+ah)-top)
        rows = self.ocr(image, roi)
        if any(re.fullmatch(pat, text) for text, _ in rows for pat in self.p['insufficient_patterns']):
            return None
        names = [(text, box) for text, box in rows
                 if nx <= box[0] < box[0]+box[2] <= nx+nw and ny <= box[1] < box[1]+box[3] <= ny+nh]
        levels = [box for text, box in names if re.fullmatch(r'推荐等级[Ll][Vv][.]?\d+', text)]
        heads = [(text, box) for text, box in names if re.fullmatch(r'[\u4e00-\u9fff]{2,12}', text)]
        buttons = self.hits(image, 'sweep')
        # Trust the combined view only when every observed level line has one
        # legible heading above it and each active button aligns with a named row.
        labels = []
        for level in levels:
            matching = [(text, box) for text, box in heads
                        if abs(box[0]-level[0]) <= 18 and 28 <= level[1]-box[1] <= 62]
            if len(matching) != 1:
                return None
            labels.extend(matching)
        if not labels or not buttons or any(not any(
                b[1]-10 <= box[1]+box[3]/2 <= b[1]+b[3]+10 for _,box in labels) for b in buttons):
            return None
        try:
            return (select_event(names, buttons),)
        except WorldEventError:
            return None  # Resolve ambiguous broad-region text with the original narrow ROIs.

    def select_target(self, *, before_input=False):
        if getattr(self, '_empty_notice', False):
            self.check_stop()
            return None
        # Same-screen stability only; never scroll in search of a preferred row.
        previous = None
        stable = 0
        def observe(image):
            nonlocal previous, stable
            hint = self.windows_target_hint(image) if not before_input and is_windows_client(self.nav) else None
            if hint:
                selection = hint[0]
            else:
                if not self.list_page(image):
                    stable = 0
                    return None
                buttons = self.hits(image, 'sweep')
                names = self.ocr(image, self.p['names_roi']) if buttons or not is_windows_client(self.nav) else []
                selection = select_event(names, buttons)
            stable = stable+1 if selection == previous else 1
            previous = selection
            return (selection,) if stable >= 2 else None
        return self.wait_for('target-stable', observe)[0]

    def sweep(self, selection, before_input):
        current = self.select_target(before_input=True) if is_windows_client(self.nav) else self.select_target()
        if current != selection:
            raise WorldEventError('event_changed_before_sweep')
        self.click(current.box, 'sweep', before_input)
        def outcome(image):
            if self.insufficient(image):
                return 'insufficient'
            return 'reward' if self.reward(image) else None
        return self.wait_for('sweep-outcome', outcome)

    def close_reward(self):
        self.wait_for('reward-before-close', self.reward)
        self.click(self.p['result_dismiss_box'], 'close-reward')
        def closed(image):
            if self.reward(image) or self.insufficient(image):
                return False
            # These same-frame foreground checks are precisely the two
            # exclusions in list_page; only the drawer title remains to check.
            drawer = self.one(image, 'list_title') if is_windows_client(self.nav) else self.list_page(image)
            return drawer or self.nav.recognize(image) in ('world', 'home')
        self.wait_for('reward-closed', closed)

    def _android_return_frame(self):
        """Wait out a partially obscured modal. An X alone never authorizes input."""
        previous = None

        def observe(image):
            nonlocal previous
            titles = self.hits(image, 'stamina_title')
            closes = self.hits(image, 'stamina_close')
            if not titles and not closes:
                return image, None
            if len(titles) != 1 or len(closes) != 1:
                previous = None
                return None
            current = titles[0], closes[0]
            if previous == current:
                return image, closes[0]
            previous = current
            return None

        return self.wait_for('return-home', observe)

    def return_home(self):
        android = not is_windows_client(self.nav)

        def stamina_closed(image):
            if android:
                return not self.stamina_obscures_drawer(image)
            return not self.one(image, 'stamina_title')

        def notice_changed(image):
            # A toast can turn into a modal. Reclassify before touching
            # anything underneath, including the dimmed event drawer.
            if android and self.stamina_obscures_drawer(image):
                return True
            return not self.insufficient(image)

        def drawer_changed(image):
            return (android and self.stamina_obscures_drawer(image)) or not self.one(image, 'list_title')

        for step in range(self.p['max_return_steps']+1):
            image, close_box = self._android_return_frame() if android else (self.capture('return-home'), None)
            if not close_box and self.reward(image):
                if step == self.p['max_return_steps']:
                    break
                self.close_reward()
                continue
            if android:
                problem = 'stamina_menu' if close_box else self.resource_notice(image)
            else:
                problem = self.insufficient(image)
            if problem == 'stamina_menu':
                if step == self.p['max_return_steps']:
                    break
                box = close_box if android else self.one(image, 'stamina_close')
                if box is None:
                    raise WorldEventError('stamina_close_missing')
                self.click(box, 'close-stamina-only')
                self.wait_for('stamina-closed', stamina_closed)
                continue
            if problem:
                # A toast may vanish by itself. A dialog needs a recognized
                # Cancel/Close button; never click a resource confirmation.
                close = [b for t, b in self.ocr(image, self.p['notice_roi']) if t in ('取消', '关闭')]
                if len(close) == 1 and step < self.p['max_return_steps']:
                    if android:
                        fresh = self.capture('before-cancel-notice')
                        if self.stamina_obscures_drawer(fresh) or not self.resource_notice(fresh):
                            continue
                        if close != [b for t, b in self.ocr(fresh, self.p['notice_roi']) if t in ('取消', '关闭')]:
                            continue
                    self.click(close[0], 'cancel-resource-notice')
                self.wait_for('resource-notice-closed', notice_changed)
                continue
            if self.one(image, 'list_title'):
                if step == self.p['max_return_steps']:
                    break
                if android and not self.list_page(self.capture('before-dismiss-list')):
                    continue
                self.click(self.p['list_dismiss_box'], 'dismiss-list')
                self.wait_for('list-closed', drawer_changed)
                continue
            state = self.nav.recognize(image)
            if state in ('home', 'world', 'secret'):
                final = self.nav.ensure_state('home')
                self.record('home_verified', state=final)
                return final
            # Wait for a recognized state; no blind Back/Esc or consumption.
            self.pause(self.p['poll_seconds'])
        raise WorldEventError('world_event_return_home_unverified')
