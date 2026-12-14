"""Game counters resolve unclear sweep results; history never disables a task."""


def reconcile_failure(port, number, result, max_sweeps=3):
    if (not getattr(port,'nav',None) or not isinstance(getattr(port,'profile',None),dict)
            or not result.get('consumption_input_attempts') or result.get('reward_before') is None):
        return False
    from runner.batch_port import BatchPort
    try:
        io=BatchPort(number,port,None,None,{})
        io.entered=True
        after=io.observe_reward()
        before=result['reward_before']
        remaining=before['remaining'] if isinstance(before,dict) else before
        completed=remaining-after['remaining']
        if not 0<=completed<=min(remaining,max_sweeps):
            raise RuntimeError('current_reward_outside_requested_batch')
        result.update(sweeps=completed,reward_after=after if isinstance(before,dict) else after['remaining'],
                      verification_basis='current_daily_reward',verified_stamina_spent=None,
                      stamina_cost_estimated=completed*io.cost,reason='daily_reward_reconciled',status='stopped')
        io.exit()
        result['final_state']='secret'
        if after['remaining']==0:result.update(status='completed',reason='zero_rewards')
        return True
    except KeyboardInterrupt:
        raise
    except Exception as error:
        result['reward_observation_error']=str(error)
        return False
