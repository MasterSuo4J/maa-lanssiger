"""Shared startup screens at 1280x720. No input or host actions."""
from maa.pipeline import JTemplateMatch

READY = {'home': 'HomeHeroes', 'world': 'WorldFloatingCity', 'secret': 'SecretTitle'}
LABELS = {'announcement': '关闭游戏公告', 'login': '进入当前区服', 'gain': '收起签到奖励',
          'sign': '关闭签到页', 'activity': '关闭活动页'}


def _match(nav, image, name, templates, roi, threshold, method=10001):
    # Inverted normalized squared difference also rejects a dimmed background.
    params = JTemplateMatch(template=templates, roi=tuple(roi), method=method,
                            threshold=[threshold] * len(templates))
    detail = nav.wait(nav.tasker.post_recognition('TemplateMatch', params, image), name).get()
    rec = detail.nodes[0].recognition if detail and detail.nodes else None
    if rec is None:
        raise RuntimeError('启动页面识别不可用 · ' + name)
    hits = list(rec.filtered_results) if rec.hit else []
    if len(hits) > 1:
        raise RuntimeError('启动页面定位不唯一 · ' + name)
    return tuple(hits[0].box) if hits else None


def _anchor(nav, image, name, roi, threshold=.96, method=10001):
    return _match(nav, image, 'Startup_' + name, [f'android_startup/{name}.png'], roi,
                  threshold, method)


def _center(box):
    x, y, w, h = box
    return (x + w // 2, y + h // 2)


def identify(nav, image, *, windows=False):
    """One screen, including foreground ownership of every possible click."""
    def hit(name, roi, *args):
        return _anchor(nav, image, name, roi, *args)

    notice = hit('notice', (747, 43, 153, 56))
    activity = hit('activity', (557, 41, 166, 64))
    if notice or activity:
        if notice and activity:
            return None
        close = hit('close' if notice else 'activity_close', (1120, 39, 74, 78))
        return (('announcement' if notice else 'activity'), _center(close)) if close else None

    # Do not dismiss a generic reward or a live purchase dialog. This is the
    # automatic login reward over the dimmed daily sign-in panel specifically.
    if hit('gain', (490, 149, 300, 103)):
        if hit('dim_sign', (65, 666, 127, 48)) and hit('gain_edge', (868, 422, 108, 92)):
            return 'gain', (1021, 511)  # verified blank area outside the card
        return None
    if hit('sign', (65, 666, 127, 48)):
        close = hit('sign_close', (1190, 10, 77, 80))
        if close and hit('review', (1117, 484, 133, 57)):
            return 'sign', _center(close)
        return None

    if hit('select', (710, 574, 124, 42)):
        # Windows has no QR button. Both clients require a pre-checked
        # agreement and a separate fresh match of the actual start button.
        if (windows or hit('scan', (1209, 137, 57, 57))) and hit('checked', (489, 668, 28, 28)):
            # The text pulses independently of these stable page anchors.
            # Check its actual position only on the final pre-click frame.
            return 'login', None
        return None

    state = nav.recognize(image)
    if state in READY:
        key = READY[state]
        node = nav.pipeline[key]
        templates = node['template']
        if _match(nav, image, key + '_foreground',
                  [templates] if isinstance(templates, str) else templates, node['roi'], .89):
            return state, None
    if windows:
        return None
    from .android_return import identify_return
    route = identify_return(nav, image)
    return (route, None) if route else None
