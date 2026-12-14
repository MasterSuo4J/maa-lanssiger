"""Finish an already-started friendship summon from its original queue receipt."""
from datetime import datetime
import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo

from runner.storage import atomic_json, now, read_json
from .maa_port import MaaDailyActionsPort


class SummonResumeUnavailable(RuntimeError):
    """No new business input was sent by this continuation."""


def _continuation_dir(source):
    return source.parent.with_name(source.parent.name + '-continuation')


def can_finish_started_summon(receipt_path):
    source = Path(receipt_path)
    try:
        receipt = read_json(source)
        zone = ZoneInfo('Asia/Shanghai')
        observed = datetime.fromisoformat(receipt['observed_at'])
        return (source.name == 'result.json' and observed.tzinfo is not None
                and observed.astimezone(zone).date() == datetime.now(zone).date()
                and receipt['task_id'] == 'MOD-06' and receipt['operation'] == 'friendship_summon'
                and receipt['mode'] == 'execute' and receipt['status'] == 'failed'
                and receipt['reason'] in ('summon_orb_changed_before_input',
                                          'summon_orb_changed_before_input_timeout')
                and receipt['active_step'] == 'activate_orb' and receipt['pending_action'] is None
                and receipt['input_attempts'] == 1 and receipt['input_actions'] == ['summon_once']
                and receipt['action_attempts'] == {'summon_once': 1}
                and receipt['completed_actions'] == ['summon_once']
                and receipt['completed_steps'] == ['initial_main', 'enter_page', 'select_friendship', 'summon_once']
                and not (_continuation_dir(source) / 'orb-dispatch.json').exists())
    except (OSError, ValueError, TypeError, KeyError):
        return False


def finish_started_summon(nav, profile, receipt_path):
    source = Path(receipt_path).resolve()
    if not can_finish_started_summon(source) or profile.get('task_id') != 'MOD-06':
        raise SummonResumeUnavailable('summon_continuation_receipt_ineligible')
    plan = read_json(source.parent.parent / 'plan.json')['plan']
    if plan['device_id'] != nav.config['address']:
        raise SummonResumeUnavailable('summon_continuation_device_mismatch')
    receipt = read_json(source)
    output = _continuation_dir(source)
    output.mkdir(exist_ok=True)
    port = MaaDailyActionsPort(nav, profile)
    dispatched = False

    def reserve_orb():
        nonlocal dispatched
        nav.check_stop()
        try:
            stream = (output / 'orb-dispatch.json').open('x', encoding='utf-8')
        except FileExistsError as error:
            raise SummonResumeUnavailable('summon_continuation_orb_already_reserved') from error
        with stream:
            json.dump(dict(action='activate_orb', source_result=str(source), reserved_at=now()), stream)
            stream.flush()
            os.fsync(stream.fileno())
        dispatched = True
        port.record('input_attempt', task_id='MOD-06', action='activate_orb', attempt=2)

    try:
        port.activate_orb(reserve_orb)
    except RuntimeError as error:
        if not dispatched:
            raise SummonResumeUnavailable(str(error)) from error
        raise
    port.finish_summon()
    final = port.return_main()
    if final not in ('home', 'world'):
        raise RuntimeError('summon_continuation_main_unverified')
    actions = ['summon_once', 'activate_orb']
    corrected = dict(receipt, status='completed', reason='configured_actions_finished', final_state=final,
                     input_attempts=2, action_attempts=dict(summon_once=1, activate_orb=1),
                     input_actions=actions, completed_actions=actions,
                     completed_steps=receipt['completed_steps'] + ['activate_orb', 'finish_summon', 'return_main'],
                     active_step=None, pending_action=None, outcome_uncertain=False,
                     observed_at=now(), original_result=str(output / 'result.json'),
                     source_result=str(source), evidence=str(nav.output))
    port.record('finished', **corrected)
    atomic_json(output / 'result.json', corrected)
    return corrected
