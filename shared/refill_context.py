"""Maa page classification shared by menu reopening and sweep recovery."""

def template(name, roi, threshold=.95):
    return dict(recognition='TemplateMatch', template=[name], roi=roi, threshold=[threshold])


def landing_selectors(number, profile):
    if number in (1, 2, 3, 4):
        keys = {1: ('gym', 'sweep_menu', 'confirmation'),
                2: ('training', 'sweep_menu', 'confirmation'),
                3: ('trial', 'menu', 'confirmation'),
                4: ('treasure', None, None)}[number]
        selectors = {'stage': profile['selectors'][keys[0]],
                     'result': profile['selectors']['result']}
        for state, key in zip(('menu', 'confirmation'), keys[1:]):
            if key: selectors[state] = profile['selectors'][key]
        return selectors
    if number == 5:
        return dict(stage=template(profile['templates']['land'], (1000,0,280,95)),
                    menu=template(profile['templates']['menu'], (695,325,290,105)),
                    confirmation=template(profile['templates']['confirm_corner'], (330,175,100,110)),
                    result=template(profile['templates']['result'], (500,55,260,100)))
    if number == 7:
        return dict(stage=template('mod_01_07/temple_title.png', (960,0,320,95), .92),
                    menu=template('mod_01_07/menu_title.png', (680,340,280,80)),
                    confirmation=template('mod_01_03/confirmation_corner.png', (345,190,120,90)),
                    result=template('mod_01_07/result_title.png', (530,60,220,85)))
    return dict(stage=dict(recognition='OCR', roi=[1050,0,230,70], threshold=.8, expected=['^律定之途$']),
                **{state: template(profile['production_templates'][key], roi)
                   for state, key, roi in (('menu','menu',(650,330,310,100)),
                       ('confirmation','confirm',(665,415,160,85)), ('result','result',(520,60,240,85)))})


def classify_landing(ui, profile, image, *, allow_result=False):
    selectors = landing_selectors(ui.number, profile)
    selectors.update(stamina=ui.profile['selectors']['stamina_title'],
                     gain=ui.profile['selectors']['hamburger_gain_title'])
    hits = set()
    for state, selector in selectors.items():
        key = 'recovery_' + state
        ui.profile['selectors'][key] = selector
        rec = ui.recognition(key, image)
        if rec is None:
            raise RuntimeError('refill_landing_recognition_unavailable_no_retry')
        count = len(rec.filtered_results) if rec.hit else 0
        if count > 1:
            raise RuntimeError('refill_landing_ambiguous_no_retry: ' + state)
        if count: hits.add(state)
    foreground = hits - {'stage'}
    forbidden={'stamina','gain'} | (set() if allow_result else {'result'})
    if (len(foreground) > 1 or foreground & forbidden
            or 'stage' not in hits):
        raise RuntimeError('refill_landing_unknown_or_old_result_no_retry')
    return next(iter(foreground)) if foreground else 'stage'
