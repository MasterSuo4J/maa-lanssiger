"""Bounded reward-driven Aniki sweep; all device IO is supplied by a MaaFW port."""
from dataclasses import asdict, dataclass
import re
import threading
import time

STAGES = (
    "安东的魔鬼训练", "琼斯的秘技", "逆袭之魂巴兰",
    "自由的战士洛基", "疾风之萨姆森", "尼姆的慈爱之间",
)


class SweepFailure(RuntimeError):
    pass


class SweepStopped(SweepFailure):
    pass


@dataclass(frozen=True)
class Reward:
    remaining: int
    total: int


def parse_reward(text):
    """Only a strict fraction; OCR corrections must not silently turn failure into zero."""
    if not isinstance(text, str):
        raise SweepFailure("reward_missing")
    match = re.fullmatch(r"\s*([0-3])\s*/\s*([23])\s*", text)
    if not match:
        raise SweepFailure(f"reward_invalid: {text!r}")
    reward = Reward(*map(int, match.groups()))
    if reward.remaining > reward.total:
        raise SweepFailure("reward_out_of_range")
    return reward


def verify_decrement(before, after):
    if after.total != before.total or after.remaining != before.remaining - 1:
        raise SweepFailure(f"reward_not_decremented_once: {before} -> {after}")


@dataclass(frozen=True)
class Selection:
    actual: str
    fallback: bool = False


@dataclass(frozen=True)
class Cost:
    stamina: int
    available_stamina: int
    text: str
    extra_resource: bool = False


@dataclass(frozen=True)
class Policy:
    # None means explicitly keep the current selection for debugging.
    stage: str | None = None
    max_seconds: float = 180
    max_sweeps: int = 3
    # Set from a real, reviewed confirmation screen, not an assumed game constant.
    verified_stamina_cost: int | None = None
    single_sweep: bool = False
    # UI-01 explicitly opts into bounded plans; legacy CLI semantics stay intact.
    bounded_plan: bool = False
    exact_stage: bool = False
    journal_consumption: bool = False

    def validate(self):
        if self.stage is not None and self.stage not in STAGES:
            raise SweepFailure("invalid_configured_stage")
        if not 0 < self.max_seconds <= 600 or not 1 <= self.max_sweeps <= 3:
            raise SweepFailure("invalid_budget")


class SweepEngine:
    def __init__(self, port, policy, stopped=None, monotonic=time.monotonic):
        self.port, self.policy = port, policy
        self.stopped = stopped or threading.Event()
        self.monotonic = monotonic
        self.deadline = 0

    def guard(self):
        if self.stopped.is_set():
            raise SweepStopped("user_stopped")
        if self.monotonic() >= self.deadline:
            raise SweepFailure("module_timeout")

    def call(self, operation, *args):
        self.guard()
        value = getattr(self.port, operation)(*args)
        self.guard()
        return value

    def verify_cost(self, cost, context="confirmation"):
        if not isinstance(cost, Cost) or cost.extra_resource:
            raise SweepFailure("unconfirmed_extra_resource")
        if self.policy.verified_stamina_cost is None:
            raise SweepFailure(f"cost_requires_review: {cost.text}")
        if cost.stamina != self.policy.verified_stamina_cost or cost.stamina < 0:
            raise SweepFailure("cost_changed")
        if cost.available_stamina < cost.stamina:
            service = getattr(self.port, "refill_service", None)
            if getattr(service, "enabled", False) is not True:
                raise SweepFailure("insufficient_stamina")
            updated = self.call("prepare_normal_refill", context, cost)
            # No recursive refill: one service call must establish enough stamina.
            if (not isinstance(updated, Cost) or updated.extra_resource
                    or updated.stamina != cost.stamina or updated.available_stamina < updated.stamina):
                raise SweepFailure("refill_cost_or_stamina_unverified")

    def run(self, resume_result=False):
        result = {"task_id": "MOD-01-01", "status": "running", "reason": None,
                  "final_state": "unknown", "configured_stage": self.policy.stage,
                  "actual_stage": None, "fallback_to_current": False,
                  "reward_before": None, "reward_after": None, "sweeps": 0, "consumption_input_attempts": 0,
                  "resume_from_result": resume_result}
        self.deadline = self.monotonic() + self.policy.max_seconds
        try:
            self.policy.validate()
            if resume_result:
                self.call("prepare_resume_result")
                current = parse_reward(self.call("read_result_reward"))
            else:
                self.call("ensure_list")
                current = parse_reward(self.call("read_list_reward"))
            result["reward_before"] = result["reward_after"] = asdict(current)
            if current.remaining == 0:
                if resume_result:
                    self.call("return_to_list")
                    if parse_reward(self.call("read_list_reward")) != current:
                        raise SweepFailure("list_counter_disagrees")
                self.call("verify_list")
                result.update(status="skipped", reason="zero_rewards", final_state="secret")
                return result
            if current.remaining > self.policy.max_sweeps and not self.policy.bounded_plan:
                raise SweepFailure("reward_exceeds_sweep_budget")
            if not resume_result:
                self.call("enter_gym")
            selection = self.call("select_stage", None if resume_result else self.policy.stage)
            if not isinstance(selection, Selection) or selection.actual not in STAGES:
                raise SweepFailure("actual_stage_unknown")
            if self.policy.exact_stage and (selection.fallback or selection.actual != self.policy.stage):
                raise SweepFailure("configured_stage_unavailable_no_substitution")
            if self.policy.stage and not selection.fallback and selection.actual != self.policy.stage:
                raise SweepFailure("selected_stage_mismatch")
            result.update(actual_stage=selection.actual, fallback_to_current=selection.fallback)
            if not resume_result:
                self.call("open_sweep")
            # Every consuming confirmation requires a fresh, verified counter and cost.
            while current.remaining:
                self.guard()
                if result["sweeps"] >= self.policy.max_sweeps:
                    raise SweepFailure("sweep_budget_exhausted")
                needs_confirmation = True
                reservation = None
                if result["sweeps"] or resume_result:
                    # Repeat can consume immediately: validate fresh visible cost BEFORE it.
                    repeat_cost = self.call("read_repeat_cost")
                    self.verify_cost(repeat_cost, "result")
                    if self.policy.journal_consumption:
                        reservation = self.call("reserve_sweep", current, repeat_cost)
                    result["consumption_input_attempts"] += 1
                    repeat_state = self.call("open_repeat")
                    if repeat_state not in ("confirmation", "result"):
                        raise SweepFailure("repeat_path_unknown")
                    needs_confirmation = repeat_state == "confirmation"
                if needs_confirmation:
                    cost = self.call("read_confirmation_cost")
                    self.verify_cost(cost)
                    if self.policy.journal_consumption and reservation is None:
                        reservation = self.call("reserve_sweep", current, cost)
                    result["consumption_input_attempts"] += 1
                    self.call("confirm_once")
                # Never retry confirm_once if the result is missing or ambiguous.
                updated = parse_reward(self.call("read_result_reward"))
                verify_decrement(current, updated)
                if self.policy.journal_consumption:
                    self.guard()
                    # Once a durable proof is written, retain its count even if
                    # stop arrives immediately afterwards. No game input here.
                    self.port.verify_sweep(reservation, updated)
                result["sweeps"] += 1
                current = updated
                result["reward_after"] = asdict(current)
                self.call("record_progress", result.copy())
                bounded = self.policy.bounded_plan and result["sweeps"] >= self.policy.max_sweeps
                if (self.policy.single_sweep or bounded) and current.remaining:
                    self.call("return_to_list")
                    final = parse_reward(self.call("read_list_reward"))
                    if final != current:
                        raise SweepFailure("list_counter_disagrees")
                    self.call("verify_list")
                    result.update(status="stopped", reason="authorized_budget_checkpoint" if bounded else "single_sweep_checkpoint", final_state="secret")
                    return result
            self.call("return_to_list")
            final = parse_reward(self.call("read_list_reward"))
            if final != current or final.remaining != 0:
                raise SweepFailure("list_counter_disagrees")
            self.call("verify_list")
            result.update(status="completed", final_state="secret")
        except (KeyboardInterrupt, SweepStopped) as error:
            self.stopped.set()
            self.port.stop()
            result.update(status="stopped", reason=str(error) or "user_stopped")
        except Exception as error:
            result.update(status="failed", reason=str(error))
            from shared.current_reward import reconcile_failure
            if not reconcile_failure(self.port,1,result,getattr(self.policy,'max_sweeps',1)):
                self.port.stop()
        return result
