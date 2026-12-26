"""One visible world event, with no resource refill or persistent execution lock.

The port owns all device observation and input.  This module only binds event
names to current visible button boxes and records the single-sweep outcome.
"""
from dataclasses import asdict, dataclass
import unicodedata


class WorldEventError(RuntimeError):
    pass


@dataclass(frozen=True)
class Selection:
    target: str
    box: tuple[int, int, int, int]
    used_fallback: bool


@dataclass(frozen=True)
class WorldEventResult:
    status: str
    reason: str
    final_state: str
    completed: int
    input_attempts: int
    target: str | None
    used_fallback: bool
    resource_insufficient: bool = False


def _text(value):
    return "".join(unicodedata.normalize("NFKC", value).split())


def _box(value):
    if len(value) != 4 or any(type(v) is not int for v in value):
        raise WorldEventError("event_box_invalid")
    x, y, w, h = value
    if not (0 <= x < x + w <= 1280 and 0 <= y < y + h <= 720):
        raise WorldEventError("event_box_invalid")
    return tuple(value)


def _same_detection(a, b):
    """Merge repeated detections, but not distinct adjacent-row controls."""
    left, top = max(a[0], b[0]), max(a[1], b[1])
    right = min(a[0] + a[2], b[0] + b[2])
    bottom = min(a[1] + a[3], b[1] + b[3])
    intersection = max(0, right - left) * max(0, bottom - top)
    union = a[2] * a[3] + b[2] * b[3] - intersection
    return intersection / union >= .75


def _unique_boxes(boxes):
    result = []
    for box in sorted((_box(b) for b in boxes), key=lambda b: (b[1], b[0], b[2], b[3])):
        if not any(_same_detection(box, found) for found in result):
            result.append(box)
    return result


def _same_row(label, button):
    # Button boxes must cover the full icon, not only its lower OCR caption.
    # The label is at the top of the event row; unlike a nearest-box rule this
    # cannot silently select the following row when the target has no button.
    center_y = label[1] + label[3] / 2
    return (button[0] >= label[0] + label[2]
            and button[1] - 10 <= center_y <= button[1] + button[3] + 10)


def select_event(ocr_rows, buttons):
    """Choose only from the current screen; never request list scrolling.

    ``ocr_rows`` contains (text, box) pairs and ``buttons`` contains full-icon
    boxes already recognized as usable by the port.  An unmatched preferred
    event is an explicit unsupported branch, not permission to substitute.
    """
    buttons = _unique_boxes(buttons)
    rows = [(_text(text), _box(box)) for text, box in ocr_rows]
    forest = _unique_boxes(box for text, box in rows if text == "森林巧遇")
    # No usable controls is the user's confirmed return-home branch even if
    # a preferred event name is visible without a usable sweep button.
    if not buttons:
        return None
    if len(forest) > 1:
        raise WorldEventError("forest_name_ambiguous")
    if forest:
        matches = [box for box in buttons if _same_row(forest[0], box)]
        if not matches:
            raise WorldEventError("forest_sweep_unavailable")
        if len(matches) != 1:
            raise WorldEventError("forest_sweep_ambiguous")
        return Selection("森林巧遇", matches[0], False)

    # The user permits any visible sweep when the preferred name is absent.
    # Do not manufacture an actual event identity from unrelated OCR text.
    return Selection("其他事件（名称未核实）", buttons[0], True)


class WorldEventRunner:
    def __init__(self, port, mode="execute"):
        if mode not in ("execute", "preview"):
            raise ValueError("invalid_mode")
        self.port, self.mode = port, mode
        self.completed = self.input_attempts = 0
        self.target = None
        self.used_fallback = False
        self.resource_insufficient = False
        self.final_state = "unknown"
        self._ran = False

    def finish(self, status, reason):
        result = WorldEventResult(status, reason, self.final_state, self.completed,
                                  self.input_attempts, self.target, self.used_fallback,
                                  self.resource_insufficient)
        self.port.record("finished", task_id="MOD-02", **asdict(result))
        return result

    def home(self):
        self.port.check_stop()
        state = self.port.return_home()
        self.final_state = state if isinstance(state, str) else "unknown"
        if state != "home":
            raise WorldEventError("return_home_unverified")

    def run(self):
        # A runner is one invocation, not a reusable consumer.  A new request
        # creates a new runner and observes the current game independently.
        if self._ran:
            raise WorldEventError("runner_already_used")
        self._ran = True
        try:
            self.port.check_stop()
            entry = self.port.enter_list()
            self.port.check_stop()
            selection = self.port.select_target()
            if selection is not None:
                self.target, self.used_fallback = selection.target, selection.used_fallback
                self.port.record("target_selected", target=self.target,
                                 used_fallback=self.used_fallback, box=selection.box)
            elif entry != "empty_event_notice":
                self.port.record("no_sweep_button")
            if self.mode == "preview":
                self.home()
                return self.finish("previewed", "preview_no_consumption")
            if selection is None:
                self.home()
                reason = "empty_event_notice" if entry == "empty_event_notice" else "no_sweep_button"
                return self.finish("completed_with_remainder", reason)

            def before_input():
                self.port.check_stop()
                if self.input_attempts:
                    raise WorldEventError("duplicate_sweep_input")
                self.input_attempts = 1
                self.port.record("sweep_input_attempt", target=self.target,
                                 used_fallback=self.used_fallback)

            self.port.check_stop()
            outcome = self.port.sweep(selection, before_input)
            if self.input_attempts != 1:
                raise WorldEventError("sweep_input_unrecorded")
            if outcome == "insufficient":
                # Keep the observed rejection even if navigating home fails.
                self.resource_insufficient = True
                self.port.record("resource_insufficient")
                self.home()
                return self.finish("completed_with_remainder", "resource_insufficient")
            if outcome != "reward":
                raise WorldEventError("sweep_result_unknown")
            self.completed = 1
            self.port.record("reward_seen", completed=1, target=self.target)
            self.port.check_stop()
            self.port.close_reward()
            self.home()
            return self.finish("completed", "event_swept")
        except KeyboardInterrupt:
            return self.finish("stopped", "user_stopped")
        except Exception as error:
            # Queue recovery owns navigation after a failure.  It must never
            # re-enter this sweep or erase an already observed reward result.
            return self.finish("failed", str(error))
