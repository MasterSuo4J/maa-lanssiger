"""Evidence-bound stage variants; keep legacy default profiles intact."""
from copy import deepcopy
from .targets import FIXED


def stage_profile(profile, key):
    result = deepcopy(profile)
    variants = result.pop('stage_variants', {})
    if key not in variants:
        return result
    variant = variants[key]
    for name, value in variant.get('overrides', {}).items():
        if name in ('selectors', 'actions'):
            result[name].update(value)
        else:
            result[name] = value
    result.setdefault('captures', []).extend(variant.get('captures', []))
    return result


def fixed_profile(profile):
    """New UI path uses task/level evidence; legacy profiles stay read-only."""
    result = deepcopy(profile)
    task = result['task_id']
    if task not in FIXED:
        return result
    result['target_mode'] = 'fixed'
    result['target'] = FIXED[task][1]
    result.pop('actual_stage_pattern', None)
    if task == 'MOD-01-02':
        result['reward_total'] = None  # bind observed denominator per run
        result['selectors']['target_name']['expected'] = ['训练十一阶$']
        result['selectors']['target_level'] = dict(recognition='OCR', roi=[522, 528, 48, 36],
                                                   threshold=.8, only_rec=True)
        result['selectors']['stamina'].update(roi=[825, 8, 112, 37], scale=3)
        result['selectors']['confirmation'] = deepcopy(result['selectors'].get('modal_corner',
            dict(recognition='TemplateMatch', template=['mod_01_03/confirmation_corner.png'],
                 roi=[345,190,120,90], threshold=[.95])))
    elif task == 'MOD-01-03':
        result['reward_total'] = None
        result['selectors']['trial'] = dict(recognition='OCR', roi=[1000,0,280,70],
                                             threshold=.9, expected=['^女神的试炼$'])
        result['selectors']['list_reward'].update(roi=[907,550,58,42], scale=3)
        result['selectors']['confirmation_text'] = dict(recognition='OCR', roi=[380,285,505,95], threshold=.7)
    elif task == 'MOD-01-07':
        result['generic_assets'] = dict(template=['mod_01_03/confirmation_corner.png',
            'mod_01_07/menu_blue_leviathan.png','mod_01_07/confirm_lv70_generic.png',
            'mod_01_07/lv70_label.png','mod_01_07/lv70_blue.png'])
    return result
