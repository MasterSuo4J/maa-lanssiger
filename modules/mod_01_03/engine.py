"""Goddess trial decisions; all game IO belongs to the MaaFramework port."""
from dataclasses import asdict, dataclass
import math
import re
import threading
import time

TASK_ID = "MOD-01-03"


class TrialFailure(RuntimeError):
    pass


@dataclass(frozen=True)
class Reward:
    remaining: int
    total: int


def parse_reward(text, total):
    if type(total) is not int or total < 1 or not isinstance(text, str):
        raise TrialFailure("reward_rule_missing")
    match = re.fullmatch(r"\s*(\d+)\s*/\s*(\d+)\s*", text)
    if not match:
        raise TrialFailure("reward_invalid")
    value = Reward(*map(int, match.groups()))
    if value.total != total or not 0 <= value.remaining <= total:
        raise TrialFailure("reward_out_of_reviewed_range")
    return value


@dataclass(frozen=True)
class Snapshot:
    reward: Reward
    stamina: int


@dataclass(frozen=True)
class Policy:
    execute: bool = False
    max_sweeps: int = 0
    stamina_budget: int = 0
    # An engineering timeout, not a claim about game duration.
    max_seconds: float = 180

    def validate(self):
        if (type(self.execute) is not bool
                or type(self.max_sweeps) is not int or self.max_sweeps < 0
                or type(self.stamina_budget) is not int or self.stamina_budget < 0
                or not math.isfinite(self.max_seconds) or not 0 < self.max_seconds <= 600):
            raise TrialFailure("invalid_policy")
        if self.execute and (not self.max_sweeps or not self.stamina_budget):
            raise TrialFailure("explicit_consumption_limits_required")
        if not self.execute and (self.max_sweeps or self.stamina_budget):
            raise TrialFailure("limits_require_execute")


class TrialEngine:
    def __init__(self, port, policy, stopped=None, monotonic=time.monotonic):
        self.port, self.policy = port, policy
        self.stopped = stopped if stopped is not None else threading.Event()
        self.clock = monotonic

    def call(self, method, *args):
        self.guard()
        value = getattr(self.port, method)(*args)
        self.guard()
        return value

    def guard(self):
        if self.stopped.is_set():
            raise KeyboardInterrupt("user_stopped")
        if self.clock() >= self.deadline:
            raise TrialFailure("module_timeout")

    def run(self):
        result = dict(task_id=TASK_ID, status="failed", reason=None, final_state="unknown",
                      configured_stage=None, actual_stage=None, target_level=75, actual_level=None,
                      reward_before=None, reward_after=None, sweeps=0,
                      consumption_input_attempts=0, verified_stamina_spent=0, sweep_records=[])
        try:
            self.policy.validate()
            self.deadline = self.clock() + self.policy.max_seconds
            self.call("validate_rules", self.policy.execute)
            self.call("ensure_list")
            reward = self.call("list_reward")
            result["reward_before"] = result["reward_after"] = asdict(reward)
            if reward.remaining == 0:
                self.call("verify_list")
                result.update(status="skipped", reason="zero_rewards", final_state="secret")
                return result
            result["actual_stage"] = self.call("enter_trial")
            result["actual_level"] = 75
            current = self.call("snapshot", "trial")
            if current.reward != reward:
                raise TrialFailure("list_and_trial_reward_disagree")
            self.call("open_menu")
            checkpoint_reason = "preview_no_consumption"
            if self.policy.execute:
                checkpoint_reason = "authorized_budget_checkpoint"
                while current.reward.remaining:
                    repeated = result["sweeps"] > 0
                    current = self.call("prepare", current, repeated)
                    result["actual_stage"] = self.call("stage")
                    cost = self.call("cost", current, repeated)
                    if type(cost) is not int or cost <= 0:
                        raise TrialFailure("cost_unverified")
                    if current.stamina < cost:
                        checkpoint_reason = "insufficient_stamina"
                        break
                    if (result["consumption_input_attempts"] >= self.policy.max_sweeps
                            or result["verified_stamina_spent"] + cost > self.policy.stamina_budget):
                        break
                    token = self.call("reserve", current, cost)
                    result["consumption_input_attempts"] += 1
                    self.call("consume_once", current, repeated)
                    after = self.call("new_result", current)
                    if (after.reward.total != current.reward.total
                            or after.reward.remaining != current.reward.remaining - 1
                            or current.stamina - after.stamina != cost):
                        raise TrialFailure("consumption_delta_unverified_no_retry")
                    self.guard()
                    proof = self.port.commit(token, after)
                    result["sweep_records"].append(dict(before=asdict(current), after=asdict(after),
                                                        cost=cost, evidence=proof))
                    result["sweeps"] += 1
                    result["verified_stamina_spent"] += cost
                    current = after
                    result["reward_after"] = asdict(after.reward)
                    if (result["sweeps"] >= self.policy.max_sweeps
                            or result["verified_stamina_spent"] + cost > self.policy.stamina_budget):
                        break
            self.call("return_to_list")
            if self.call("list_reward") != current.reward:
                raise TrialFailure("exit_reward_disagrees")
            self.call("verify_list")
            status = "completed" if current.reward.remaining == 0 else "stopped"
            reason = "zero_rewards" if status == "completed" else checkpoint_reason
            result.update(status=status, reason=reason, final_state="secret")
        except KeyboardInterrupt:
            self.stopped.set()
            self.port.stop()
            result.update(status="stopped", reason="user_stopped", final_state="unknown")
        except Exception as error:
            result.update(status="failed", reason=str(error), final_state="unknown")
            from shared.current_reward import reconcile_failure
            if not reconcile_failure(self.port,3,result,getattr(self.policy,'max_sweeps',1)):
                self.port.stop()
        return result
