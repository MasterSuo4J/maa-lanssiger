"""MOD-01-04 decisions. Game input and recognition live in the MaaFramework port."""
from dataclasses import dataclass
import math
import re
import threading
import time

TASK_ID = "MOD-01-04"


class TreasureFailure(RuntimeError):
    pass


def parse_reward(value, maximum):
    """The sampled card has an integer after its key, with no denominator."""
    if type(maximum) is not int or maximum < 1 or not isinstance(value, str):
        raise TreasureFailure("reward_rule_missing")
    match = re.fullmatch(r"\s*(\d+)\s*", value)
    if not match or int(match[1]) > maximum:
        raise TreasureFailure("reward_unreadable_or_out_of_range")
    return int(match[1])


@dataclass(frozen=True)
class Policy:
    mode: str = "check"
    max_sweeps: int = 0
    max_seconds: float = 180

    def validate(self):
        if (self.mode not in ("check", "preview", "execute")
                or type(self.max_sweeps) is not int or self.max_sweeps < 0
                or not isinstance(self.max_seconds, (int, float))
                or not math.isfinite(self.max_seconds) or not 0 < self.max_seconds <= 600):
            raise TreasureFailure("invalid_policy")
        if self.mode != "execute" and self.max_sweeps:
            raise TreasureFailure("limits_require_execute")


class TreasureEngine:
    def __init__(self, port, policy, stopped=None, monotonic=time.monotonic):
        self.port, self.policy = port, policy
        self.stopped = stopped if stopped is not None else threading.Event()
        self.clock = monotonic

    def guard(self):
        if self.stopped.is_set():
            raise KeyboardInterrupt("user_stopped")
        if self.clock() >= self.deadline:
            raise TreasureFailure("module_timeout")

    def call(self, method, *args):
        self.guard()
        value = getattr(self.port, method)(*args)
        self.guard()
        return value

    def run(self):
        result = dict(task_id=TASK_ID, status="failed", reason=None, final_state="unknown",
                      configured_stage=None, actual_stage=None, reward_before=None, reward_after=None,
                      sweeps=0, consumption_input_attempts=0, sweep_records=[])
        try:
            self.policy.validate()
            self.deadline = self.clock() + self.policy.max_seconds
            self.call("validate_rules", self.policy.mode == "execute")
            self.call("ensure_list")
            before = self.call("list_reward")
            result["reward_before"] = result["reward_after"] = before
            if before == 0:
                self.call("verify_list")
                result.update(status="skipped", reason="zero_rewards", final_state="secret")
                return result
            result["actual_stage"] = self.call("enter_treasure")
            current = self.call("snapshot", "treasure")
            if current != before:
                raise TreasureFailure("list_and_treasure_reward_disagree")
            if self.policy.mode == "execute":
                # A strictly decreasing nonnegative counter bounds the number
                # of inputs by its initial value even without a CLI limit.
                limit = min(before, self.policy.max_sweeps or before)
                while current:
                    repeated = result["sweeps"] > 0
                    if result["consumption_input_attempts"] >= limit:
                        result["reason"] = "sweep_limit_reached"
                        break
                    self.call("verify_input_context", current, repeated)
                    token = self.call("reserve", current)
                    result["consumption_input_attempts"] += 1
                    self.call("consume_once", repeated)
                    after = self.call("snapshot", "result")
                    if type(after) is not int or not 0 <= after < current:
                        raise TreasureFailure("consumption_delta_unverified_no_retry")
                    self.guard()
                    proof = self.port.commit(token, after)
                    result["sweep_records"].append(dict(before=current, after=after, evidence=proof))
                    result["sweeps"] += 1
                    result["reward_after"] = after
                    current = after
            self.call("return_to_list")
            if self.call("list_reward") != current:
                raise TreasureFailure("exit_reward_disagrees")
            self.call("verify_list")
            if self.policy.mode == "preview":
                result.update(status="previewed", reason="preview_no_consumption", final_state="secret")
            elif current == 0:
                result.update(status="completed", reason="reward_exhausted", final_state="secret")
            else:
                result.update(status="stopped", reason=result["reason"] or "reward_remains", final_state="secret")
        except KeyboardInterrupt:
            self.stopped.set()
            self.port.stop()
            result.update(status="stopped", reason="user_stopped", final_state="unknown")
        except Exception as error:
            result.update(status="failed", reason=str(error), final_state="unknown")
            from shared.current_reward import reconcile_failure
            if not reconcile_failure(self.port,4,result,getattr(self.policy,'max_sweeps',1)):
                self.port.stop()
        return result
