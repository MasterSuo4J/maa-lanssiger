"""Bounded delegation: no guessed availability, retry or result dismissal."""
from dataclasses import dataclass
import math
import threading
import time

TASK_ID = 'MOD-01-06'


class TrialFailure(RuntimeError):
    pass


@dataclass(frozen=True)
class Policy:
    mode: str = 'preview'
    max_seconds: float = 120

    def validate(self):
        if self.mode not in ('preview', 'execute'):
            raise TrialFailure('invalid_mode')
        if (isinstance(self.max_seconds, bool) or not isinstance(self.max_seconds, (int, float))
                or not math.isfinite(self.max_seconds) or not 0 < self.max_seconds <= 300):
            raise TrialFailure('invalid_timeout')


def list_swipes():
    # Browse lower cards with the finger moving upwards, in landscape bounds.
    return [(650, 600, 650, 200, 550)] * 2


class TrialEngine:
    def __init__(self, port, policy, stopped=None, clock=time.monotonic):
        self.port, self.policy = port, policy
        self.stopped = stopped if stopped is not None else threading.Event()
        self.clock = clock

    def guard(self):
        if self.stopped.is_set():
            raise KeyboardInterrupt
        if self.clock() >= self.deadline:
            raise TrialFailure('module_timeout')

    def call(self, name, *args):
        self.guard()
        value = getattr(self.port, name)(*args)
        self.guard()
        return value

    def run(self, from_confirmation=False, from_result=False):
        result = dict(task_id=TASK_ID, status='failed', reason=None, final_state='unknown',
                      configured_stage=None, actual_stage=None, reward_before=None,
                      reward_after=None, confirm_input_attempts=0,
                      business_success_assumed=False, evidence=[])
        try:
            self.policy.validate()
            self.deadline = self.clock() + self.policy.max_seconds
            if from_result and (from_confirmation or self.policy.mode != 'execute'):
                raise TrialFailure('invalid_resume_mode')
            self.call('preflight', 'finalize' if from_result else self.policy.mode, self.deadline, self.stopped)
            if from_result:
                token = self.call('resume_result')
                result['source_run_id'] = token['run_id']
                self.call('finish_pending_result')
                self.call('return_to_list')
                self.call('verify_list')
                self.call('settle', token, 'success_assumed_by_user_rule')
                result.update(status='completed', reason='segmented_result_return_verified',
                              final_state='secret', business_success_assumed=True)
                return result
            if not from_confirmation:
                self.call('ensure_list')
                self.call('enter_card')
                self.call('verify_page')
                if self.policy.mode == 'preview':
                    self.call('return_to_list')
                    self.call('verify_list')
                    result.update(status='previewed', reason='no_consumption', final_state='secret')
                    return result
                cycle = self.call('delegation_state')
                if cycle == 'weekly_trials_completed':
                    self.call('return_to_list')
                    self.call('verify_list')
                    result.update(status='completed',reason=cycle,final_state='secret')
                    return result
                if cycle in ('gray_recorded_this_cycle','already_attempted_today'):
                    self.call('return_to_list')
                    self.call('verify_list')
                    result.update(status='skipped',reason=cycle,final_state='secret')
                    return result
                if cycle == 'new_cycle_requires_confirmation':
                    self.call('return_to_list')
                    self.call('verify_list')
                    result.update(status='stopped',reason='new_cycle_rule_requires_confirmation_no_input',final_state='secret')
                    return result
                if cycle != 'daily_delegation_authorized':
                    raise TrialFailure('cycle_not_authorized_no_input')
                self.call('open_delegation')
            self.call('verify_confirmation')
            if self.policy.mode == 'preview':
                result.update(status='stopped', reason='preview_no_confirmation_input')
                return result
            token = self.call('reserve_confirmation')
            self.call('confirm_once', token)
            outcome = self.call('observe_after_confirmation')
            if outcome == 'insufficient':
                self.call('cancel_insufficient')
                self.call('observe_button_after_confirmation')
                self.call('return_to_list')
                self.call('verify_list')
                self.call('settle', token, 'insufficient_cancelled')
                result.update(status='skipped', reason='insufficient_stamina_cancelled', final_state='secret')
            else:
                result['business_success_assumed'] = True
                if outcome == 'result':
                    self.call('dismiss_result')
                elif outcome != 'page':
                    result.update(status='stopped', reason='confirmation_submitted_unknown_exit_no_retry')
                    return result
                self.call('observe_button_after_confirmation')
                self.call('return_to_list')
                self.call('verify_list')
                self.call('settle', token, 'success_assumed_by_user_rule')
                result.update(status='completed', reason='confirmation_accepted_by_user_rule', final_state='secret')
        except KeyboardInterrupt:
            self.stopped.set()
            self.port.stop()
            result.update(status='stopped', reason='user_stopped')
        except Exception as error:
            self.port.stop()
            result['reason'] = str(error)
        finally:
            result['confirm_input_attempts'] = getattr(self.port, 'confirm_input_attempts', 0)
            result['evidence'] = list(getattr(self.port, 'evidence', []))
            result['cycle_observation'] = getattr(self.port, 'cycle_observation', None)
            result['cycle_classification'] = getattr(self.port, 'cycle_classification', None)
        return result
