"""Native MaaFramework navigation and fixed daily actions (no resource accounting)."""
import hashlib
import json
import re
import time
from pathlib import Path

import cv2
from maa.pipeline import JColorMatch, JOCR, JTemplateMatch
from runner.clients import is_windows_client
from shared.evidence import derived


OPERATIONS = {'MOD-06': 'friendship_summon', 'MOD-10': 'friends_exchange',
              'MOD-11': 'task_rewards'}


def checked_template_hashes(profile, root, index):
    """Verify just the runtime images referenced by this action's profile."""
    required = set()
    for spec in profile['templates'].values():
        names = spec.get('template', [])
        names = [names] if isinstance(names, str) else names
        required.update('resource/image/' + name for name in names)
    indexed = {asset['path']: asset for asset in index['assets']}
    if not required <= indexed.keys():
        raise RuntimeError('daily_actions_asset_not_indexed')
    hashes = {name: indexed[name]['sha256'] for name in sorted(required)}
    for name, expected in hashes.items():
        path = root / name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise RuntimeError('daily_actions_asset_missing_or_changed:' + name)
    return hashes


def validate_profile(profile, root):
    if profile.get('task_id') not in OPERATIONS or OPERATIONS[profile['task_id']] != profile.get('operation'):
        raise RuntimeError('daily_actions_profile_mismatch')
    root = Path(root)
    index = json.loads((root / profile['source_index']).read_text(encoding='utf8'))
    checked_template_hashes(profile, root, index)
    for spec in profile['templates'].values():
        names = spec.get('template', [])
        names = [names] if isinstance(names, str) else names
        if not names and not spec.get('expected'):
            raise RuntimeError('daily_actions_empty_recognition')
        if any(not (root / 'resource/image' / name).is_file() for name in names):
            raise RuntimeError('daily_actions_template_missing')
        x, y, w, h = spec['roi']
        if not (0 <= x < x+w <= 1280 and 0 <= y < y+h <= 720):
            raise RuntimeError('daily_actions_invalid_roi')
    for key in ('wait_seconds', 'animation_seconds', 'poll_seconds'):
        if not 0 < profile[key] <= 120:
            raise RuntimeError('daily_actions_invalid_timeout')
    if not 1 <= profile['max_back_clicks'] <= 10 or not 1 <= profile['max_list_swipes'] <= 20:
        raise RuntimeError('daily_actions_invalid_navigation_bound')
    return index


class MaaDailyActionsPort:
    def __init__(self, nav, profile):
        self.nav, self.p = nav, profile
        self.task_id = profile['task_id']
        self._task_claim_dispatched = False
        self._orb_dispatched = False
        self._in_page = False

    def check_stop(self):
        self.nav.check_stop()

    def record(self, event, **data):
        from runner.storage import append_event
        append_event(self.nav.output / 'daily-actions-events.jsonl', event, **data)
        self.nav.record('daily_actions_' + event, **data)
        if event in ('finished', 'input_attempt', 'failed', 'stopped'):
            self.nav.evidence_store.checkpoint(self.task_id + ':' + event, count=1)

    def capture(self, label):
        return self.nav.capture(self.task_id + ':' + label)

    def pause(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.check_stop()
            time.sleep(min(.05, max(0, end-time.monotonic())))

    def hits(self, image, name):
        spec = self.p['templates'][name]
        if not spec.get('template'):
            return []
        templates = spec['template'] if isinstance(spec['template'], list) else [spec['template']]
        thresholds = [spec['threshold']] * len(templates)
        if (name == 'gift_all' and is_windows_client(self.nav)
                and 'gift_all_windows' in self.p['templates']):
            windows = self.p['templates']['gift_all_windows']
            templates = [*templates, windows['template']]
            thresholds.append(windows['threshold'])
        if spec.get('grayscale'):
            gray = cv2.cvtColor(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
            image = derived(self.nav, gray, image, (0, 0, image.shape[1], image.shape[0]))
        detail = self.nav.wait(self.nav.tasker.post_recognition('TemplateMatch', JTemplateMatch(
            template=templates, roi=tuple(spec['roi']), threshold=thresholds),
            image), self.task_id + ':match:' + name).get()
        rec = detail.nodes[0].recognition if detail and detail.nodes else None
        boxes = []
        for hit in (rec.filtered_results if rec and rec.hit else []):
            box = tuple(hit.box)
            # Different existing back artwork can report the same button.
            if not any(abs(box[0]+box[2]/2-b[0]-b[2]/2) < 15 and
                       abs(box[1]+box[3]/2-b[1]-b[3]/2) < 15 for b in boxes):
                boxes.append(box)
        return boxes

    def one(self, image, name):
        boxes = self.hits(image, name)
        if len(boxes) > 1:
            raise RuntimeError(name + '_ambiguous')
        if boxes:
            return self.enabled_box(image, name, boxes[0])
        spec = self.p['templates'][name]
        expected = spec.get('expected')
        if not expected:
            return None
        detail = self.nav.wait(self.nav.tasker.post_recognition('OCR', JOCR(
            roi=tuple(spec['roi']), expected=expected, threshold=.6), image),
            self.task_id + ':ocr:' + name).get()
        rec = detail.nodes[0].recognition if detail and detail.nodes else None
        boxes = [tuple(hit.box) for hit in (rec.filtered_results if rec and rec.hit else [])
                 if any(re.fullmatch(pattern, re.sub(r'\s+', '', hit.text)) for pattern in expected)]
        if len(boxes) > 1:
            raise RuntimeError(name + '_ocr_ambiguous')
        return self.enabled_box(image, name, boxes[0]) if boxes else None

    def enabled_box(self, image, name, box):
        color = self.p['templates'][name].get('active_blue')
        if not color:
            return box
        # The disabled button has the same text. Only the enabled artwork
        # contains the blue field surrounding the letters.
        count = max(1, round(box[2] * box[3] * color['minimum_ratio']))
        detail = self.nav.wait(self.nav.tasker.post_recognition('ColorMatch', JColorMatch(
            roi=box, method=cv2.COLOR_BGR2HSV, lower=[color['lower']], upper=[color['upper']],
            count=count, connected=False), image), self.task_id + ':blue:' + name).get()
        rec = detail.nodes[0].recognition if detail and detail.nodes else None
        return box if rec and rec.hit else None

    def task_button_state(self, image):
        if self.one(image, 'claim_tasks_disabled') and self.one(image, 'tasks_page_title'):
            return 'disabled'
        if self.one(image, 'claim_tasks'):
            return 'available'
        return None

    def wait_for(self, label, probe, seconds=None):
        end = time.monotonic() + (seconds if seconds is not None else self.p['wait_seconds'])
        while time.monotonic() < end:
            self.check_stop()
            found = probe(self.capture(label))
            if found:
                return found
            self.pause(self.p['poll_seconds'])
        raise RuntimeError(label + '_timeout')

    def click(self, box, label, before_input=None):
        self.check_stop()
        x, y, w, h = box
        if not (0 <= x < x+w <= 1280 and 0 <= y < y+h <= 720):
            raise RuntimeError('daily_actions_invalid_click')
        self.nav.evidence_store.persist(self.nav.evidence_store.latest,
                                       self.task_id + ':' + label, roi=box)
        if before_input is not None:
            before_input()
        self.check_stop()
        self.nav.wait(self.nav.controller.post_click(int(x+w/2), int(y+h/2)),
                      self.task_id + ':' + label)
        # These inputs lead to an independently identified destination. Allow
        # the existing page/orb probe to observe it as soon as it is visible.
        if not (is_windows_client(self.nav) and label in (
                'entry_home', 'entry_world', 'summon_once')):
            self.pause(self.p['action_delay_seconds'])

    def click_named(self, name, before_input=None, *, observed=False):
        if not observed or not is_windows_client(self.nav):
            self.wait_for(name, lambda image: self.one(image, name))
        # Every input uses a new observation, including after animated entry.
        box = self.one(self.capture('before-' + name), name)
        if box is None:
            raise RuntimeError(name + '_changed_before_input')
        self.click(box, name, before_input)

    def page_visible(self, image):
        """A foreground panel takes precedence over main-page anchors behind it."""
        if self.task_id == 'MOD-10':
            return bool(self.one(image, 'gift_all') or self.one(image, 'claim_friends'))
        if self.task_id == 'MOD-11':
            return bool(self.task_button_state(image))
        return bool(self.one(image, 'summon_title') or self.one(image, 'orb'))

    def return_main(self):
        for attempt in range(self.p['max_back_clicks'] + 1):
            def main_or_back(image):
                state = self.nav.recognize(image)
                if state in ('home', 'world') and not self.page_visible(image):
                    return state, None
                box = self.one(image, 'back')
                return ('back', box) if box else None
            state, box = self.wait_for('return-main', main_or_back)
            if state in ('home', 'world'):
                self._in_page = False
                self.record('main_returned', state=state)
                return state
            if attempt == self.p['max_back_clicks']:
                break
            self.click_named('back', observed=True)
        raise RuntimeError('return_main_no_progress')

    def enter_page(self):
        image = self.capture('before-entry')
        state = self.nav.recognize(image)
        if state not in ('home', 'world'):
            raise RuntimeError('main_changed_before_entry')
        self.click_named('entry_' + state)
        self._in_page = True
        if self.task_id == 'MOD-10':
            self.wait_for('friends-page', lambda im: self.one(im, 'gift_all') and self.one(im, 'claim_friends'))
        elif self.task_id == 'MOD-11':
            button = self.wait_for('tasks-page', self.task_button_state)
            if button == 'disabled':
                button = self.task_button_state(self.capture('verify-disabled-claim'))
                if not button:
                    raise RuntimeError('task_claim_state_changed')
                if button == 'disabled':
                    self.nav.evidence_store.persist(self.nav.evidence_store.latest, 'task-claim-disabled', full=True)
            return button
        else:
            self.wait_for('summon-page', lambda im: self.one(im, 'summon_title'))

    def gift_all(self, before_input):
        self.click_named('gift_all', before_input)

    def claim_friends(self, before_input):
        self.click_named('claim_friends', before_input)

    def select_friendship(self):
        for attempt in range(self.p['max_list_swipes'] + 1):
            image = self.capture('summon-list')
            if self.one(image, 'friendship_tab'):
                self.click_named('friendship_tab', observed=True)
                self.wait_for('friendship-page', lambda im: self.one(im, 'summon_once'))
                return
            if not self.one(image, 'summon_title'):
                raise RuntimeError('summon_list_page_changed')
            if attempt == self.p['max_list_swipes']:
                break
            # Right column; finger moves upward to reveal the bottom entries.
            self.check_stop()
            self.nav.wait(self.nav.controller.post_swipe(*self.p['list_swipe']),
                          self.task_id + ':list-to-bottom')
            self.pause(self.p['action_delay_seconds'])
        raise RuntimeError('friendship_tab_not_found_at_list_bottom')

    def summon_once(self, before_input):
        # The visible friendship selection and its unique single-summon button
        # are navigation context, not a resource or reward verification gate.
        self.click_named('summon_once', before_input)
        self.wait_for('summon-orb', self.orb_box)

    def orb_box(self, image):
        original = self.one(image, 'orb')
        if original or 'orb_left' not in self.p['templates'] or 'orb_right' not in self.p['templates']:
            return original
        # The animation moves the sphere vertically and tints the scene. Two
        # distinct markings on the sphere must move together on the same frame.
        left = self.one(image, 'orb_left')
        if not left:
            return None
        right = self.one(image, 'orb_right')
        if not right or abs(right[0]-left[0]-173) > 8 or abs(right[1]-left[1]-85) > 8:
            return None
        return left[0], left[1], right[0]+right[2]-left[0], right[1]+right[3]-left[1]

    def activate_orb(self, before_input):
        if self._orb_dispatched:
            raise RuntimeError('summon_orb_already_dispatched')
        box = self.wait_for('summon_orb_changed_before_input', self.orb_box)
        x, y, w, h = box
        cx, cy = int(x+w/2), int(y+h/2)
        self.check_stop()
        self.nav.evidence_store.persist(self.nav.evidence_store.latest, 'summon-orb', roi=box)
        before_input()
        self.check_stop()
        self._orb_dispatched = True
        self.nav.wait(self.nav.controller.post_swipe(cx, cy, min(1279, cx+40), cy, 300),
                      self.task_id + ':orb-drag')
        self.pause(self.p['action_delay_seconds'])

    def finish_summon(self):
        if not self._orb_dispatched:
            raise RuntimeError('summon_animation_without_orb')
        end = time.monotonic() + self.p['animation_seconds']
        while time.monotonic() < end:
            self.check_stop()
            image = self.capture('summon-animation')
            if self.one(image, 'confirm'):
                self.click_named('confirm', observed=True)
                self.wait_for('summon-returned', lambda im: self.one(im, 'summon_once'))
                return
            # Input is restricted to the current single summon animation;
            # never redispatch the summon button or repeat the orb drag.
            if self.nav.recognize(image) in ('home', 'world', 'secret') or self.one(image, 'summon_once'):
                raise RuntimeError('summon_animation_unexpected_page')
            self.click(tuple(self.p['animation_center']), 'advance-animation')
        raise RuntimeError('summon_animation_timeout')

    def claim_tasks(self, before_input):
        def dispatch():
            before_input()
            self._task_claim_dispatched = True
        self.click_named('claim_tasks', dispatch)

    def close_task_rewards(self):
        if not self._task_claim_dispatched:
            raise RuntimeError('task_reward_close_without_claim')
        image = self.capture('task-reward-close')
        # The first upper-left click dismisses the reward overlay. The next
        # recognized Back in return_main exits. If already on main, do neither.
        if self.nav.recognize(image) in ('home', 'world') and not self.page_visible(image):
            return
        self.click(tuple(self.p['reward_outside']), 'reward-outside')

    def recover_main(self):
        """Navigation only after a failed run; no gift, claim, orb or summon."""
        for attempt in range(self.p['max_back_clicks'] + 1):
            image = self.capture('recovery')
            state = self.nav.recognize(image)
            if state == 'secret' or (state in ('home', 'world') and not self.page_visible(image)):
                return state
            if attempt == self.p['max_back_clicks']:
                break
            # Queue recovery constructs a fresh port without the failed
            # run's orb/animation context. A generic Confirm may submit an
            # unrelated modal, so recovery can only use a recognized Back.
            if self.one(image, 'back'):
                self.click_named('back', observed=True)
            else:
                raise RuntimeError('daily_actions_recovery_page_unknown')
        raise RuntimeError('daily_actions_recovery_no_progress')
