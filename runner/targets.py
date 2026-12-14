"""UI-03 target intentions. Keys are protocol identifiers, never OCR names."""
DEFAULT_SWEEP_REQUEST = 3
FIXED = {'MOD-01-02': ('training_11_lv65', '训练十一阶 · Lv65', 65, 10),
         'MOD-01-03': ('trial_lv75', 'Lv75扫荡', 75, 30),
         'MOD-01-05': ('bond_lv70', 'Lv70扫荡', 70, 20),
         'MOD-01-07': ('temple_lv70', 'Lv70扫荡', 70, 20)}
CURRENT = 'entered_current_lv75'
CURRENT_TASKS = ('MOD-01-01', 'MOD-01-08')
LEGACY_FIXED = {'MOD-01-02': ('current_verified_training_11', 'lancer_training_11', 'cavalry_training_11'),
                'MOD-01-03': ('current_verified_fafnir_75', 'ice_dragon_75', 'thunder_dragon_75'),
                'MOD-01-05': ('current_verified_lv70',),
                'MOD-01-07': ('current_valkyrie_lv70', 'leviathan_lv70', 'scylla_lv70')}


def stage_options(cap):
    return {s.key: s for s in (*cap.stages, *((cap.default_stage,) if cap.default_stage else ())) }


def default_mode(task_id):
    return 'fixed' if task_id in FIXED else 'current' if task_id in CURRENT_TASKS else None
