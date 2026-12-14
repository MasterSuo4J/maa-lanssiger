"""Angelica training: bounded decisions; device operations belong to the MaaFW port."""
from dataclasses import asdict, dataclass
import re
import threading
import time

TASK_ID = "MOD-01-02"
TARGET = "魔物训练十一阶"


class TrainingFailure(RuntimeError):
    pass


@dataclass(frozen=True)
class Count:
    remaining: int
    total: int


def fraction(text, total):
    if type(total) is not int or total < 1 or not isinstance(text, str):
        raise TrainingFailure("counter_rule_or_text_missing")
    match = re.fullmatch(r"\s*(\d+)\s*/\s*(\d+)\s*", text)
    if not match:
        raise TrainingFailure("counter_invalid: " + repr(text))
    value = Count(*map(int, match.groups()))
    if value.total != total or not 0 <= value.remaining <= total:
        raise TrainingFailure("counter_out_of_reviewed_range")
    return value


@dataclass(frozen=True)
class Snapshot:
    reward: Count
    stamina: int


@dataclass(frozen=True)
class Policy:
    # All consuming limits are explicit, with zero as the default.
    execute: bool = False
    max_sweeps: int = 0
    stamina_budget: int = 0
    max_seconds: float = 180
    target: str = TARGET

    def validate(self):
        if self.target not in (TARGET, '枪兵训练十一阶','骑兵训练十一阶', '训练十一阶 · Lv65'):
            raise TrainingFailure('target_not_reviewed')
        if (type(self.max_sweeps) is not int or type(self.stamina_budget) is not int
                or not 0 <= self.max_sweeps <= 3 or not 0 <= self.stamina_budget <= 30
                or not 0 < self.max_seconds <= 600):
            raise TrainingFailure("invalid_budget")
        if self.execute and (not self.max_sweeps or not self.stamina_budget):
            raise TrainingFailure("explicit_consumption_limits_required")


class TrainingEngine:
    def __init__(self, port, policy, stopped=None, monotonic=time.monotonic):
        self.port, self.policy = port, policy
        self.stopped = stopped if stopped is not None else threading.Event()
        self.monotonic = monotonic

    def guard(self):
        if self.stopped.is_set():
            raise KeyboardInterrupt("user_stopped")
        if self.monotonic() >= self.deadline:
            raise TrainingFailure("module_timeout")

    def call(self, method, *args):
        self.guard()
        value = getattr(self.port, method)(*args)
        self.guard()
        return value

    def run(self, resume_result=False):
        self.deadline = self.monotonic() + self.policy.max_seconds
        result = dict(task_id=TASK_ID, status="running", reason=None, final_state="unknown",
                      configured_stage="训练十一阶", actual_stage=None,
                      reward_before=None, reward_after=None, sweeps=0, consumption_input_attempts=0,
                      verified_stamina_spent=0, resume_from_result=resume_result)
        try:
            self.policy.validate()
            self.call("validate_rules", self.policy.execute)
            if resume_result:
                if not self.policy.execute:
                    raise TrainingFailure("result_resume_requires_execute")
                current = self.call("read_repeat_state")
                reward = current.reward
            else:
                self.call("ensure_list")
                reward = self.call("list_reward")
            result["reward_before"] = result["reward_after"] = asdict(reward)
            if reward.remaining == 0:
                if resume_result:
                    self.call("return_to_list")
                    if self.call("list_reward") != reward:
                        raise TrainingFailure("zero_result_and_list_disagree")
                self.call("verify_list")
                result.update(status="skipped", reason="zero_rewards", final_state="secret")
                return result
            if not resume_result:
                self.call("enter_training")
                current = self.call("snapshot")
            if current.reward != reward:
                raise TrainingFailure("list_and_training_reward_disagree")
            result.update(actual_stage=self.policy.target, actual_level=65)
            if not self.policy.execute:
                self.call("preview_menu", current)
                self.call("return_to_list")
                if self.call("list_reward") != reward:
                    raise TrainingFailure("preview_changed_reward")
                self.call("verify_list")
                result.update(status="stopped", reason="preview_no_consumption", final_state="secret")
                return result
            while current.reward.remaining:
                self.guard()
                at_result = resume_result or result["sweeps"] > 0
                if at_result:
                    fresh = self.call("read_repeat_state")
                    if fresh.reward != current.reward:
                        raise TrainingFailure("repeat_reward_changed")
                    current = fresh
                cost = self.call("reviewed_repeat_cost" if at_result else "reviewed_cost", current)
                if (type(cost) is not int or cost <= 0 or current.stamina < cost):
                    raise TrainingFailure("cost_or_stamina_unverified")
                if (result["consumption_input_attempts"] >= self.policy.max_sweeps
                        or result["verified_stamina_spent"] + cost > self.policy.stamina_budget):
                    break
                if not at_result:
                    self.call("prepare_confirmation", current)
                # Journal before input. Uncertain outcomes stay pending and cannot auto-retry.
                reservation = self.call("reserve", current, cost)
                result["consumption_input_attempts"] += 1
                self.call("repeat_once" if at_result else "confirm_once")
                updated = self.call("new_result", current, cost)
                if (updated.reward.total != current.reward.total
                        or updated.reward.remaining != current.reward.remaining - 1
                        or current.stamina - updated.stamina != cost):
                    raise TrainingFailure("result_counter_or_stamina_delta_unverified")
                self.guard()
                # Persistence completes without a post-call cancellation gap:
                # a committed sweep must remain visible in the returned count.
                self.port.verify_reservation(reservation, updated)
                result["sweeps"] += 1
                result["verified_stamina_spent"] += cost
                current = updated
                result.update(reward_after=asdict(current.reward))
                self.call("record_progress", result.copy())
                if (not current.reward.remaining
                        or result["sweeps"] >= self.policy.max_sweeps
                        or result["verified_stamina_spent"] + cost > self.policy.stamina_budget):
                    break
            self.call("return_to_list")
            if self.call("list_reward") != current.reward:
                raise TrainingFailure("exit_reward_disagrees")
            self.call("verify_list")
            if not current.reward.remaining:
                result.update(status="completed", reason="zero_rewards", final_state="secret")
            else:
                reason = "authorized_budget_checkpoint"
                result.update(status="stopped", reason=reason, final_state="secret")
        except KeyboardInterrupt as error:
            self.stopped.set()
            self.port.stop()
            result.update(status="stopped", reason=str(error) or "user_stopped")
        except Exception as error:
            result.update(status="failed", reason=str(error), final_state="unknown")
            from shared.current_reward import reconcile_failure
            if not reconcile_failure(self.port,2,result,getattr(self.policy,'max_sweeps',1)):
                self.port.stop()
        return result
