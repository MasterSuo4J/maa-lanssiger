"""Bounded claim orchestration. Unconfirmed outcomes never become success."""
from dataclasses import dataclass
import math
import threading
import time

TASK_ID = "MOD-01-09"


class PolarFailure(RuntimeError):
    pass


@dataclass(frozen=True)
class Policy:
    mode: str = "preview"
    max_seconds: float = 120

    def validate(self):
        if self.mode not in ("preview", "execute"):
            raise PolarFailure("invalid_mode")
        if (isinstance(self.max_seconds, bool)
                or not isinstance(self.max_seconds, (int, float))
                or not math.isfinite(self.max_seconds)
                or not 0 < self.max_seconds <= 300):
            raise PolarFailure("invalid_timeout")


def list_swipes():
    """1000 landscape pixels, split inside the card list. Verify after each.

    Browsing towards lower cards moves the finger upwards. This mapping must
    be verified on the target environment; it is not a 1000px screen endpoint.
    """
    return [(650, 590, 650, 590 - distance, 550)
            for distance in (350, 350, 300)]


class PolarEngine:
    def __init__(self, port, policy, stopped=None, clock=time.monotonic):
        self.port, self.policy = port, policy
        self.stopped = stopped if stopped is not None else threading.Event()
        self.clock = clock

    def guard(self):
        if self.stopped.is_set():
            raise KeyboardInterrupt
        if self.clock() >= self.deadline:
            raise PolarFailure("module_timeout")

    def call(self, method, *args):
        self.guard()
        value = getattr(self.port, method)(*args)
        self.guard()
        return value

    def run(self):
        result = dict(task_id=TASK_ID, status="failed", reason=None,
                      final_state="unknown", configured_stage=None,
                      actual_stage=None, reward_before=None, reward_after=None,
                      claim_state=None, claim_input_attempts=0, evidence=[])
        try:
            self.policy.validate()
            self.deadline = self.clock() + self.policy.max_seconds
            self.call("preflight", self.policy.mode)
            self.call("ensure_list")
            self.call("enter_card")
            self.call("verify_page")
            button = self.call("read_button")
            result["claim_state"] = button
            if button not in ("gray", "available"):
                raise PolarFailure("claim_button_unknown_no_input")
            if button == "available" and self.policy.mode == "preview":
                result.update(status="stopped", reason="preview_no_claim_input")
                return result
            if button == "gray":
                # A business skip is confirmed; the common exit contract is not.
                if not self.call("return_ready"):
                    result.update(status="stopped", reason="reward_cap_return_unreviewed")
                    return result
                outcome = "skipped", "reward_cap"
            else:
                token = self.call("reserve_claim")
                self.guard()
                # Count the attempt before submitting input, including timeouts.
                result["claim_input_attempts"] = 1
                self.call("claim_once", token)
                self.call("capture_after_claim")
                # Only the reviewed success rule can turn input into a receipt.
                if not self.call("success_ready"):
                    result.update(status="stopped", reason="claim_result_unreviewed_no_retry")
                    return result
                self.call("verify_claim_success", token)
                if not self.call("return_ready"):
                    result.update(status="stopped", reason="claim_verified_return_unreviewed")
                    return result
                outcome = "completed", "claim_verified"
            self.call("return_to_list")
            self.call("verify_list")
            result.update(status=outcome[0], reason=outcome[1], final_state="secret")
        except KeyboardInterrupt:
            self.stopped.set()
            self.port.stop()
            result.update(status="stopped", reason="user_stopped")
        except Exception as error:
            self.port.stop()
            result["reason"] = str(error)
        finally:
            result["evidence"] = list(getattr(self.port, "evidence", []))
            result["claim_input_attempts"] = getattr(
                self.port, "claim_input_attempts", result["claim_input_attempts"])
        return result
