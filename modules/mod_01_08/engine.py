"""Reward-driven decisions for 律定之途; a MaaFramework port owns all device IO.

The port contract requires evidence before each transition. The MaaFramework
port is wired; unresolved historical input and unverified nonzero paths stay gated.
"""
from dataclasses import dataclass
import math
import threading
import time


TASK_ID = "MOD-01-08"


class PathFailure(RuntimeError):
    pass


def count(value):
    if type(value) is not int or value < 0:
        raise PathFailure("reward_unreadable")
    return value


@dataclass(frozen=True)
class Policy:
    stage: str | None = None
    max_sweeps: int | None = None
    max_seconds: float = 180
    mode: str = "preview"
    target_mode: str = "explicit"

    def validate(self):
        if self.mode not in ("preview", "execute"):
            raise PathFailure("invalid_mode")
        if self.stage is not None and (not isinstance(self.stage, str) or not self.stage.strip()):
            raise PathFailure("invalid_stage_choice")
        if self.max_sweeps is not None and (type(self.max_sweeps) is not int or self.max_sweeps < 1):
            raise PathFailure("invalid_sweep_limit")
        if self.target_mode not in ('explicit', 'current'):
            raise PathFailure('invalid_target_mode')
        if self.target_mode == 'current' and (self.stage is not None or self.max_sweeps is None):
            raise PathFailure('current_mode_requires_bounded_count_and_no_explicit_stage')
        if self.mode == "execute" and self.stage is None and self.target_mode != 'current':
            raise PathFailure("explicit_stage_required")
        if (not isinstance(self.max_seconds, (int, float))
                or isinstance(self.max_seconds, bool)
                or not math.isfinite(self.max_seconds)
                or not 0 < self.max_seconds <= 600):
            raise PathFailure("invalid_timeout")


class PathEngine:
    """Pure orchestration; the port must verify the exact page and append a
    durable consumption reservation before it sends any sweep input."""

    def __init__(self, port, policy, stopped=None, clock=time.monotonic):
        self.port = port
        self.policy = policy
        self.stopped = stopped if stopped is not None else threading.Event()
        self.clock = clock

    def guard(self):
        if self.stopped.is_set():
            raise KeyboardInterrupt("user_stopped")
        if self.clock() >= self.deadline:
            raise PathFailure("module_timeout")

    def call(self, method, *args):
        self.guard()
        result = getattr(self.port, method)(*args)
        self.guard()
        return result

    def run(self):
        result = dict(task_id=TASK_ID, status="failed", reason=None,
                      final_state="unknown", configured_stage=self.policy.stage,
                      actual_stage=None, reward_before=None, reward_after=None,
                      sweeps=0, consumption_input_attempts=0, evidence=[])
        try:
            self.policy.validate()
            self.deadline = self.clock() + self.policy.max_seconds
            # Must reject unreviewed profiles before navigation or any device IO.
            self.call("preflight", self.policy)
            self.call("ensure_list")
            before = count(self.call("read_list_reward"))
            result["reward_before"] = before
            result["reward_after"] = before
            result["evidence"].append(self.call("last_evidence"))
            if before == 0:
                # The zero-at-list shortcut is still unverified for this MOD.
                self.call("verify_zero_rule")
                self.call("verify_list")
                result.update(status="skipped", reason="zero_rewards",
                              final_state="secret")
                return result
            if self.policy.target_mode == 'current':
                self.call('enter_card')
                result['actual_stage'] = self.call('bind_current')
            else:
                if self.policy.stage is None:
                    raise PathFailure('stage_choice_required')
                self.call('enter_card')
                available = self.call('read_available_stages')
                if not isinstance(available, (list, tuple)) or self.policy.stage not in available:
                    raise PathFailure('chosen_stage_not_verified_open')
                result['actual_stage'] = self.call('select_stage', self.policy.stage)
                if result['actual_stage'] != self.policy.stage:
                    raise PathFailure('selected_stage_mismatch')
            self.call("open_sweep_page")
            current = count(self.call("read_sweep_reward"))
            if current != before:
                raise PathFailure("list_and_sweep_reward_disagree")
            if self.policy.mode == "execute":
                while current:
                    if (self.policy.max_sweeps is not None and
                            result["consumption_input_attempts"] >= self.policy.max_sweeps):
                        break
                    self.call("verify_sweep_context", current)
                    token = self.call("reserve", current)
                    result["consumption_input_attempts"] += 1
                    # The pre-input count is no longer a confirmed post-input count.
                    result["reward_after"] = None
                    self.call("sweep_once", token)
                    after = count(self.call("read_result_reward"))
                    if after != current-1:
                        raise PathFailure("reward_not_decreased_no_retry")
                    self.guard()
                    # Persistence and returned accounting form one local step;
                    # cancellation must not hide an already settled input.
                    self.port.commit(token, after)
                    result["sweeps"] += 1
                    result["reward_after"] = after
                    result["evidence"].append(self.call("last_evidence"))
                    current = after
            self.call("return_to_list")
            if count(self.call("read_list_reward")) != current:
                raise PathFailure("exit_reward_disagrees")
            self.call("verify_list")
            result["final_state"] = "secret"
            if self.policy.mode == "preview":
                result.update(status="previewed", reason="no_consumption")
            elif current == 0:
                result.update(status="completed", reason="reward_zero_verified")
            else:
                result.update(status="stopped", reason="authorized_budget_checkpoint")
        except KeyboardInterrupt:
            self.stopped.set()
            self.port.stop()
            result.update(status="stopped", reason="user_stopped")
        except Exception as error:
            result["reason"] = str(error)
            from shared.current_reward import reconcile_failure
            if not reconcile_failure(self.port,8,result,getattr(self.policy,'max_sweeps',1)):
                self.port.stop()
        return result
