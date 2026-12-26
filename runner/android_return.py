"""Single-frame Android startup exits. No queue, resource or journal operations."""
from maa.pipeline import JColorMatch, JOCR

from modules.daily_actions.maa_port import MaaDailyActionsPort
from modules.mod_02.maa_port import MaaWorldEventPort
from modules.mod_05.maa_port import MaaArenaPort
from modules.mod_07.maa_port import MaaFatePort
from shared.refill_context import landing_selectors
from .profiles import fixed_profile
from .storage import ROOT, read_json


def _profile(module):
    return read_json(ROOT / 'modules' / ('mod_' + module) / 'profile.json')


def _bright(nav, image, box):
    # Normalized matches survive dark overlays. The sampled foreground arrow,
    # X and panel labels each retain at least 200 near-white pixels.
    if not box:
        return False
    params = JColorMatch(roi=tuple(box), lower=[[220, 220, 220]], upper=[[255, 255, 255]],
                         count=150, connected=False)
    detail = nav.wait(nav.tasker.post_recognition('ColorMatch', params, image), 'ReturnBrightness').get()
    rec = detail.nodes[0].recognition if detail and detail.nodes else None
    return bool(rec and rec.hit)


def _box(nav, image, spec):
    if spec.get('recognition') == 'OCR':
        params = JOCR(roi=tuple(spec['roi']), threshold=spec['threshold'], expected=spec['expected'])
        detail = nav.wait(nav.tasker.post_recognition('OCR', params, image), 'ReturnTitle').get()
        rec = detail.nodes[0].recognition if detail and detail.nodes else None
        hits = rec.filtered_results if rec and rec.hit else []
    else:
        name, threshold = spec['template'], spec['threshold']
        if isinstance(name, list):
            name, threshold = name[0], threshold[0]
        hits = nav.template_hits(image, name, spec['roi'], threshold)
    return tuple(hits[0].box) if len(hits) == 1 else None


def _back_page(nav, image, daily, back):
    # A generic arrow alone cannot authorize leaving a battle or an unknown page.
    pages = []
    for n in range(1, 10):
        p = _profile(f'01_{n:02d}')
        if n == 3:
            p = fixed_profile(p)  # Trial's title artwork changes with the dragon.
        if n == 6:
            title = p['page_title']
        elif n == 9:
            title = p['page_anchors'][0]
        else:
            title = landing_selectors(n, p)['stage']
        if _box(nav, image, title):
            pages.append((n, p))
    if len(pages) > 1:
        return None
    # Sweep confirmations leave a fully lit Back arrow underneath. Only the
    # red Cancel button is an exit, never the blue confirmation on its right.
    trial = _profile('01_03')
    corner = _box(nav, image, trial['selectors']['confirmation'])
    cancel = _box(nav, image, trial['actions']['cancel_confirmation'])
    if corner or cancel:
        prompt = dict(recognition='OCR', roi=(350, 260, 600, 130),
                      expected=['^是否确认要扫荡'], threshold=.7)
        if (pages and pages[0][0] in (1, 2, 3, 5, 7, 8) and corner
                and _bright(nav, image, cancel) and _box(nav, image, prompt)):
            return f'return:cancel:sweep:{pages[0][0]}', cancel
        return None
    if pages:
        n, profile = pages[0]
        if n not in (6, 9):
            selectors = landing_selectors(n, profile)
            if any(_box(nav, image, selectors[k]) for k in ('result', 'confirmation') if k in selectors):
                return None
            if 'menu' in selectors and _box(nav, image, selectors['menu']):
                return f'return:blessing:{n}', back
        return f'return:stage:{n}', back
    if len(daily.hits(image, 'tasks_page_title')) == 1:
        return 'return:back:tasks', back
    fate = MaaFatePort(nav, _profile('07'))
    if fate.one(image, 'fragments_active') or fate.one(image, 'fragments_inactive'):
        return 'return:back:fate', back
    friends = MaaDailyActionsPort(nav, _profile('10'))
    if len(friends.hits(image, 'gift_all')) == len(friends.hits(image, 'claim_friends')) == 1:
        return 'return:back:friends', back
    return None


def _exit(nav, image):
    nav.check_stop()
    if image is None or image.shape[:2] != (720, 1280):
        return None
    world = MaaWorldEventPort(nav, _profile('02'))
    title = world.one(image, 'stamina_title')
    if title:
        close = world.one(image, 'stamina_close')
        if _bright(nav, image, title) and _bright(nav, image, close):
            return 'return:stamina', close
        return None
    drawer = world.one(image, 'list_title')
    if drawer:
        if _bright(nav, image, drawer) and world.list_page(image):
            return 'return:world:drawer', world.p['list_dismiss_box']
        return None
    arena = MaaArenaPort(nav, _profile('05'))
    quick, modes = arena.menu(image), arena.one(image, 'mode')
    if quick and modes:
        return None
    if _bright(nav, image, quick):
        return 'return:arena:menu', arena.p['menu_dismiss_box']
    if _bright(nav, image, modes):
        return 'return:arena:modes', arena.p['modes_dismiss_box']
    if quick or modes:
        return None
    daily = MaaDailyActionsPort(nav, _profile('11'))
    backs = daily.hits(image, 'back')
    if len(backs) != 1 or not _bright(nav, image, backs[0]):
        return None
    if arena.one(image, 'list_title'):
        return ('return:arena:list', backs[0]) if arena.list_page(image) else None
    if nav.recognize(image) != 'unknown':
        return None
    return _back_page(nav, image, daily, backs[0])


def identify_return(nav, image) -> str | None:
    selected = _exit(nav, image)
    return selected[0] if selected else None


def dispatch_return(nav, image, state):
    """Only the caller's freshly rechecked page may receive its one exit click."""
    selected = _exit(nav, image)
    if not selected or selected[0] != state:
        raise RuntimeError('android_return_page_changed')
    x, y, w, h = selected[1]
    if not (0 <= x < x+w <= 1280 and 0 <= y < y+h <= 720):
        raise RuntimeError('android_return_invalid_box')
    nav.check_stop()
    nav.wait(nav.controller.post_click(x+w//2, y+h//2), 'AndroidReturn')
