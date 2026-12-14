"""Daily sweeps: one initial reward read, bounded inputs, one final reward read.

Intermediate settlements are navigation state. An unclear outcome is checked
against the current game reward; historical records never disable execution.
"""
import threading
from shared.sweep_journal import SweepJournal


class ResourceBlocked(RuntimeError):
    pass


class SweepBatch:
    def __init__(self,io,journal,limit,context,stopped=None):
        self.io,self.journal,self.limit,self.context=io,journal,limit,context
        self.stopped=stopped or threading.Event()

    def guard(self):
        if self.stopped.is_set():raise KeyboardInterrupt('user_stopped')

    def run(self):
        r=dict(status='failed',reason=None,final_state='unknown',reward_before=None,reward_after=None,
               sweeps=0,consumption_input_attempts=0,verified_stamina_spent=None,
               stamina_cost_estimated=0,verification_basis='daily_reward_batch',batch_planned=0,
               actual_stage=None,actual_level=None)
        r['ticket_usage_tracked']=False
        reserved=False
        batch_started=False
        try:
            self.guard()
            before=self.io.start()
            if self.journal.pending is not None:
                self.journal.observe(before,self.io.evidence(),reason='fresh_run')
            r.update(reward_before=before,reward_after=before,actual_stage=self.io.actual,
                     actual_level=self.io.level)
            count=min(before['remaining'],self.limit)
            r['batch_planned']=count
            if not count:
                self.io.exit();r.update(status='skipped',reason='zero_rewards',final_state='secret')
                return r
            try:self.io.prepare()
            except ResourceBlocked:raise
            except Exception as error:
                if str(error) in ('law_free_sweeps_exhausted_ticket_limit_reached',
                                  'sweep_ticket_module_out_of_scope','sweep_ticket_inventory_empty',
                                  'law_ticket_inventory_empty'):
                    raise ResourceBlocked(str(error)) from error
                if hasattr(self.io, 'save_failure'):self.io.save_failure(str(error))
                if not self.io.recover_menu(self.journal,count,'prepare'):raise
                self.io.ready_confirmation()
            self.guard()
            self.journal.reserve(self.context['run_id'],self.context['plan_hash'],before,count,
                                 dict(stage=self.io.actual,level=self.io.level),self.io.evidence())
            reserved=batch_started=True
            for index in range(count):
                self.guard()
                if index and hasattr(self.io,'prepare_next'):
                    try:self.io.prepare_next()
                    except ResourceBlocked:raise
                    except Exception as error:
                        if hasattr(self.io, 'save_failure'):self.io.save_failure(str(error))
                        if not self.io.recover_menu(self.journal,count-index,'prepare_next'):raise
                        self.io.ready_confirmation()
                    self.guard()
                self.journal.attempt();r['consumption_input_attempts']+=1;r['reward_after']=None
                try:
                    self.io.sweep(index>0)
                except Exception as error:
                    if hasattr(self.io, 'save_failure'):self.io.save_failure(str(error))
                    operation=getattr(self.io,'input_operation',lambda repeated:'repeat' if repeated else 'confirm')(index>0)
                    if not self.io.recover_menu(self.journal,count-index,operation):raise
                    # The recognized hamburger menu proves this attempt was
                    # blocked before a sweep. Retry only this known branch.
                    self.io.ready_confirmation()
                    self.guard();self.journal.attempt();r['consumption_input_attempts']+=1
                    self.io.resume(index>0)
                self.journal.result_seen(self.io.evidence())
                progress=getattr(self.io,'progress',None)
                if progress:progress(index+1,count)
            self.guard()
            after=self.io.finish()
            self.io.verify_tickets()
            self.journal.commit(after,self.io.evidence());reserved=False
            r.update(sweeps=count,reward_after=after,stamina_cost_estimated=count*self.io.cost)
            self.guard();self.io.exit()
            r.update(status='completed' if after['remaining']==0 else 'stopped',
                     reason='zero_rewards' if after['remaining']==0 else 'authorized_budget_checkpoint',final_state='secret')
        except ResourceBlocked as error:
            r['reason']=str(error)
            if not reserved:
                r.update(status='stopped',sweeps=0,reward_after=r['reward_before'])
                try:
                    self.io.exit()
                    r.update(status='skipped',final_state='secret')
                except Exception:pass
                return r
            # A blocked menu is a known no-sweep branch. Preserve earlier
            # results using a boundary observation if it can be read.
            try:
                after=(r['reward_before'] if self.journal.seen==0
                       else self.io.finish(blocked=True))
                self.io.verify_tickets()
                self.journal.commit(after,self.io.evidence());reserved=False
                r.update(sweeps=self.journal.seen,reward_after=after,
                         stamina_cost_estimated=self.journal.seen*self.io.cost,status='stopped')
            except Exception:pass
        except KeyboardInterrupt:
            if hasattr(self.io, 'save_failure'):self.io.save_failure('user_stopped')
            self.stopped.set();r.update(status='stopped',reason='user_stopped')
        except Exception as error:
            r['reason']=str(error)
            if hasattr(self.io, 'save_failure'):self.io.save_failure(str(error))
            # Missing settlement/exit proof is resolved by the actual reward,
            # not by a durable ban. Extra reads happen only on this branch.
            if reserved and not self.stopped.is_set() and hasattr(self.io,'observe_reward'):
                try:
                    after=self.io.observe_reward()
                    before=r['reward_before']
                    completed=before['remaining']-after['remaining']
                    if after['total']!=before['total'] or not 0<=completed<=r['batch_planned']:
                        raise RuntimeError('current_reward_outside_requested_batch')
                    self.journal.observe(after,self.io.evidence());reserved=False
                    r.update(sweeps=completed,reward_after=after,
                             stamina_cost_estimated=completed*self.io.cost,
                             verification_basis='current_daily_reward',status='stopped',
                             reason='daily_reward_reconciled')
                except KeyboardInterrupt:
                    self.stopped.set();r.update(status='stopped',reason='user_stopped')
                except Exception as observation_error:
                    r['reason']+='; current_reward_unreadable: '+str(observation_error)
                else:
                    try:
                        self.guard()
                        self.io.exit()
                    except KeyboardInterrupt:
                        self.stopped.set();r.update(status='stopped',reason='user_stopped')
                    except Exception as exit_error:
                        r['reason'] += '; exit_failed: ' + str(exit_error)
                    else:
                        r['final_state']='secret'
                        if after['remaining']==0:r.update(status='completed',reason='zero_rewards')
                        elif completed and completed<r['batch_planned']:
                            # Continue only the observed remainder after a verified exit.
                            if hasattr(self.io,'context'):self.io.context['previous_reward']=after
                            rest=SweepBatch(self.io,self.journal,r['batch_planned']-completed,self.context,self.stopped).run()
                            rest['sweeps']+=completed
                            rest['batch_planned']=r['batch_planned']
                            rest['reward_before']=before
                            rest['verification_basis']='current_daily_reward'
                            rest['consumption_input_attempts']+=r['consumption_input_attempts']
                            rest['stamina_cost_estimated']=rest['sweeps']*self.io.cost
                            return rest
        if reserved:r['historical_notes']=['本次结果未确认；下次读取当前游戏奖励，不锁定任务']
        r['blocked_menu_attempts']=self.journal.blocked if batch_started else 0
        r['result_pages_seen']=self.journal.seen if batch_started else 0
        return r


def execute_batch(root,number,port,task,row,limit,context,stopped):
    from .batch_port import BatchPort
    reward_max = port.profile.get('reward_max', 3) if number == 4 else 3
    path=root/f'runs/mod_01_{number:02d}/batches.jsonl'
    journal=SweepJournal(path, reward_max=reward_max)
    io=BatchPort(number,port,task,row,context)
    return SweepBatch(io,journal,limit,context,stopped).run()


def execute_module_batch(root,n,nav,profile,stopped,task,row,limit,context,bind_target):
    profile=dict(profile,reward_check_mode='batch')
    if n==1:
        from .gym import PlannedGymPort,GymJournal
        port=PlannedGymPort(nav,profile,stopped,GymJournal(root/'runs/mod_01_01/consumption.jsonl'),
                            None if task.target_mode=='current' else row.stage_key,
                            context['run_id'],context['plan_hash'])
        port.on_target_bound=bind_target
    elif n==2:
        from modules.mod_01_02.maa_port import MaaTrainingPort
        port=MaaTrainingPort(nav,profile,stopped)
    elif n==3:
        from modules.mod_01_03.maa_port import MaaTrialPort
        port=MaaTrialPort(nav,profile,stopped)
    elif n==4:
        from modules.mod_01_04.maa_port import MaaTreasurePort
        port=MaaTreasurePort(nav,profile,stopped)
    elif n==5:
        from modules.mod_01_05.maa_port import MaaBondPort
        port=MaaBondPort(nav,profile,stopped,None,context.get('ticket_budget'))
    elif n==7:
        from modules.mod_01_07.maa_port import MaaTemplePort
        port=MaaTemplePort(nav,profile,context['run_id'],context['run_id']+':'+row.stage_key)
    else:
        from modules.mod_01_08.maa_port import MaaPathPort
        from modules.mod_01_08.engine import Policy
        port=MaaPathPort(nav,profile,context['run_id'],None,context.get('ticket_budget'))
        port.preflight(Policy(stage=None if task.target_mode=='current' else row.stage_key,
                              max_sweeps=limit,mode='execute',target_mode=task.target_mode or 'explicit'))
        port.on_target_bound=bind_target
    return execute_batch(root,n,port,task,row,limit,context,stopped)
