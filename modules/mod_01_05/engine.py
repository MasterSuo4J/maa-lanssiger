"""Bounded reward-driven MOD-01-05 decisions with durable consumption proofs."""
from dataclasses import dataclass
import threading
import time


TASK_ID = "MOD-01-05"


class BondFailure(RuntimeError):
    pass


def parse_reward(text):
    """Only the sampled current/total display shape is accepted."""
    import re
    match = re.fullmatch(r"\s*(\d+)\s*/\s*(\d+)\s*", text or "")
    if not match:
        raise BondFailure("reward_unreadable")
    current, total = map(int, match.groups())
    if total not in (1, 2, 3) or not 0 <= current <= total:
        raise BondFailure("reward_out_of_reviewed_range")
    return current, total


@dataclass(frozen=True)
class Policy:
    mode: str = "check"
    max_seconds: float = 180
    max_sweeps: int = 0

    def validate(self):
        if self.mode not in ("check", "preview", "execute") or not 0 < self.max_seconds <= 600:
            raise BondFailure("invalid_policy")
        if type(self.max_sweeps) is not int or not 0 <= self.max_sweeps <= 2:
            raise BondFailure('invalid_sweep_limit')
        if self.mode == 'execute' and not self.max_sweeps:
            raise BondFailure('explicit_consumption_limit_required')


class BondEngine:
    def __init__(self, port, policy, stopped=None, clock=time.monotonic):
        self.port, self.policy = port, policy
        self.stopped = stopped if stopped is not None else threading.Event()
        self.clock = clock

    def guard(self):
        if self.stopped.is_set():
            raise KeyboardInterrupt("user_stopped")
        if self.clock() >= self.deadline:
            raise BondFailure("module_timeout")

    def call(self, name, *args):
        self.guard()
        value = getattr(self.port, name)(*args)
        self.guard()
        return value

    def run(self):
        result = dict(task_id=TASK_ID, status="failed", reason=None, final_state="unknown",
                      configured_stage=None, actual_stage=None, reward_before=None,
                      reward_after=None, sweeps=0, consumption_input_attempts=0)
        try:
            self.policy.validate()
            self.deadline = self.clock() + self.policy.max_seconds
            if self.policy.mode == 'execute':
                self.call('validate_execution', self.policy.max_sweeps)
            self.call("ensure_list")
            reward = self.call("list_reward")
            result["reward_before"] = result["reward_after"] = reward
            if reward == 0:
                self.call("verify_list")
                result.update(status="skipped", reason="zero_rewards", final_state="secret")
                return result
            self.call("enter_land")
            inside = self.call("land_reward")
            if inside != reward:
                raise BondFailure("list_and_land_reward_disagree")
            if self.policy.mode == 'execute':
                while inside and result['sweeps'] < self.policy.max_sweeps:
                    repeated = result['sweeps'] > 0
                    before = self.call('prepare', inside, repeated)
                    if before['cost'] != 20 or before['stamina'] < before['cost']:
                        raise BondFailure('insufficient_stamina_no_refill')
                    token = self.call('reserve', before)
                    result['consumption_input_attempts'] += 1
                    self.call('consume_once', before, repeated)
                    after = self.call('new_result', before)
                    if (after['reward'] != inside - 1
                            or before['stamina'] - after['stamina'] != before['cost']):
                        raise BondFailure('reward_or_stamina_delta_unverified_no_retry')
                    self.port.commit(token, after)
                    result['sweeps'] += 1
                    inside = result['reward_after'] = after['reward']
                result['actual_stage'] = 'Lv70同排蓝色秘境祝福球'
                result['verified_stamina_spent'] = result['sweeps'] * 20
            self.call("return_to_list")
            if self.call("list_reward") != inside:
                raise BondFailure("exit_reward_disagrees")
            self.call("verify_list")
            if self.policy.mode == 'execute':
                result.update(status='completed' if inside == 0 else 'stopped',
                              reason='zero_rewards' if inside == 0 else 'authorized_budget_checkpoint', final_state='secret')
            else:
                result.update(status="previewed", reason="no_consumption", final_state="secret")
        except KeyboardInterrupt:
            result.update(status="stopped", reason="user_stopped")
        except Exception as error:
            result["reason"] = str(error)
            from shared.current_reward import reconcile_failure
            reconcile_failure(self.port,5,result,getattr(self.policy,'max_sweeps',1))
        return result
