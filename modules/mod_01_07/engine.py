"""MOD-01-07 reward driven decisions. Device IO belongs to the MaaFramework port."""
from dataclasses import dataclass
import math
import threading
import time


TASK_ID = "MOD-01-07"


class TempleFailure(RuntimeError):
    pass


def require_reward(value):
    """The daily reward remaining count is exactly zero or one."""
    if type(value) is not int or value not in (0, 1):
        raise TempleFailure("reward_unreadable_or_out_of_range")
    return value


@dataclass(frozen=True)
class Policy:
    mode: str = "preview"
    max_seconds: float = 180

    def validate(self):
        if (self.mode not in ("preview", "execute")
                or not isinstance(self.max_seconds, (int, float))
                or not math.isfinite(self.max_seconds)
                or not 0 < self.max_seconds <= 600):
            raise TempleFailure("invalid_policy")


class TempleEngine:
    def __init__(self, port, policy, stopped=None, clock=time.monotonic):
        self.port, self.policy = port, policy
        self.stopped = stopped if stopped is not None else threading.Event()
        self.clock = clock

    def guard(self):
        if self.stopped.is_set():
            raise KeyboardInterrupt("user_stopped")
        if self.clock() >= self.deadline:
            raise TempleFailure("module_timeout")

    def call(self, name, *args):
        self.guard()
        value = getattr(self.port, name)(*args)
        self.guard()
        return value

    def run(self):
        result = dict(task_id=TASK_ID, status="failed", reason=None,
                      final_state="unknown", configured_stage=None,
                      actual_stage=None, reward_before=None, reward_after=None,
                      sweeps=0, consumption_input_attempts=0, evidence=[])
        result.update(target_level=70,actual_level=None)
        try:
            self.policy.validate()
            self.deadline = self.clock() + self.policy.max_seconds
            self.call("validate_profile", self.policy.mode)
            self.call("ensure_list")
            result["actual_stage"] = self.call("enter_temple")
            before = require_reward(self.call("read_reward"))
            result["reward_before"] = before
            result["evidence"].append(self.port.last_evidence())
            if before == 1 and self.policy.mode == "execute":
                # Validation and authorization precede the fsynced reservation.
                self.call("prepare_sweep")
                result['actual_level']=70
                reservation = self.call("reserve", before)
                result["reward_after"] = None
                result["consumption_input_attempts"] = 1
                self.call("consume_once")
                after = require_reward(self.call("read_reward"))
                if after != 0:
                    raise TempleFailure("reward_not_zero_no_retry")
                self.guard()
                # Keep the verified count if stop arrives just after fsync.
                self.port.commit(reservation, after)
                result["sweeps"] = 1
                result["reward_after"] = after
                result["evidence"].append(self.port.last_evidence())
            else:
                result["reward_after"] = before
            self.call("return_to_list")
            self.call("verify_list")
            result["final_state"] = "secret"
            if before == 0:
                result.update(status="skipped", reason="zero_rewards")
            elif self.policy.mode == "preview":
                result.update(status="previewed", reason="no_consumption")
            else:
                result.update(status="completed", reason="reward_zero_verified")
        except KeyboardInterrupt:
            self.stopped.set()
            self.port.stop()
            result.update(status="stopped", reason="user_stopped")
        except Exception as error:
            result["reason"] = str(error)
            from shared.current_reward import reconcile_failure
            if not reconcile_failure(self.port,7,result,getattr(self.policy,'max_sweeps',1)):
                self.port.stop()
        return result
