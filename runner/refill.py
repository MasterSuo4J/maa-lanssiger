"""Bind one common refill service at verified pre-consumption checkpoints."""
from shared.evidence import capture, reference, checkpoint, protect, keep_recent, derived
def attach_refill(port,number,row,refill):
    if refill is None or not refill.enabled:
        return port
    context=dict(task_id=f'MOD-01-{number:02d}',stage=row.stage_key if row else None)

    if number in (2,3):
        original=port.snapshot
        def snapshot(*args):
            value=original(*args)
            if number==3 and args!=('trial',):
                return value
            required=min(value.reward.remaining,row.max_sweeps)*(10 if number==2 else 30)
            if refill.ensure(number,required,context):
                updated=original(*args)
                if updated.reward!=value.reward:
                    raise RuntimeError('reward_changed_during_shared_refill')
                return updated
            return value
        port.snapshot=snapshot
    elif number==5:
        original=port.land_reward
        def land_reward():
            reward=original()
            port.target(port.frame('refill-target-check'))
            if refill.ensure(number,min(reward,row.max_sweeps)*20,context) and original()!=reward:
                raise RuntimeError('reward_changed_during_shared_refill')
            return reward
        port.land_reward=land_reward
    elif number==1:
        original=port.select_stage
        def select(stage):
            selection=original(stage)
            from modules.mod_01_01.engine import parse_reward
            before=parse_reward(port.text('result_reward'))
            if refill.ensure(number,min(before.remaining,row.max_sweeps)*20,context):
                if parse_reward(port.text('result_reward'))!=before or port.selected()!=selection.actual:
                    raise RuntimeError('gym_context_changed_during_shared_refill')
            return selection
        port.select_stage=select
    elif number==7:
        original=port.prepare_sweep
        def prepare():
            actual=port.read_object()
            if port.profile.get('target_mode') != 'fixed' and actual!=port.profile.get('actual_stage_pattern','瓦尔基里'):
                raise RuntimeError('temple_object_changed_before_refill')
            from modules.mod_01_07.maa_port import _match_one
            image=capture(port.nav, 'refill-lv70-context')
            _match_one(port.nav,image,'mod_01_07/lv70_label.png',(590,505,240,85),.95,'RefillLv70')
            before=port.read_reward()
            if refill.ensure(number,20 if before else 0,context) and port.read_reward()!=before:
                raise RuntimeError('temple_reward_changed_during_refill')
            return original()
        port.prepare_sweep=prepare
    elif number==8:
        def wrap(original):
            def select(*args):
                actual=original(*args)
                image=port.inspector.frame('refill-reward-check')
                before=port.inspector.fraction(image,(770,0,65,50),'RefillReward')
                if refill.ensure(number,min(before[0],row.max_sweeps)*20,context):
                    image=port.inspector.frame('after-refill-reward')
                    if port.inspector.fraction(image,(770,0,65,50),'RefillReward')!=before:
                        raise RuntimeError('law_reward_changed_during_refill')
                    # Observe the bound target; never select/reset in current mode.
                    port.selected=port.inspector.observe_current(actual)
                return actual
            return select
        port.select_stage=wrap(port.select_stage)
        port.bind_current=wrap(port.bind_current)
    return port
