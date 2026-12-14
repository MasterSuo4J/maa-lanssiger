"""Single-screen, current-free-count workflow. No device or hero-name logic."""
import re
import unicodedata


class FateError(RuntimeError):
    pass


def parse_free_count(text):
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))
    match = re.fullmatch(r"([0-9]+)\+([0-9]+)", text)
    if not match:
        raise FateError("free_count_unreadable")
    return int(match[1])


def ordered_boxes(boxes, row_tolerance=30):
    """Group by y before sorting x; merge overlapping detections."""
    rows = []
    for box in sorted(boxes, key=lambda b: (b[1], b[0])):
        x, y, w, h = box
        if w <= 0 or h <= 0:
            continue
        if any(abs(x-b[0]) < 15 and abs(y-b[1]) < 15 for row in rows for b in row):
            continue
        row = next((r for r in rows if abs(y-r[0][1]) <= row_tolerance), None)
        if row is None:
            rows.append([tuple(box)])
        else:
            row.append(tuple(box))
    return [b for row in rows for b in sorted(row, key=lambda b: b[0])]


class FateEngine:
    def __init__(self, port, mode="execute", max_recoveries=3, *, unresolved_stops=False):
        if mode not in ("execute", "preview"):
            raise ValueError("invalid_mode")
        self.port, self.mode = port, mode
        self.max_recoveries = max_recoveries
        self.unresolved_stops = unresolved_stops
        self.cursor = 0
        self.initial = self.remaining = None
        self.pending = None
        self.pending_blocked = False
        self.inputs = self.results = self.recoveries = 0
        self.refill_attempts = 0
        self.refill_status = "not_requested"
        self.refill_error = None
        self.anomalies = []

    def event(self, kind, **data):
        self.port.record(kind, **data)

    def read_count(self):
        count = self.port.read_free()
        if type(count) is not int or count < 0:
            raise FateError("free_count_invalid")
        if self.remaining is not None and count > self.remaining:
            raise FateError("free_count_increased")
        if self.initial is None:
            self.initial = count
        self.remaining = count
        self.event("free_count", remaining=count, cursor=self.cursor)
        return count

    def open_current_menu(self):
        boxes = ordered_boxes(self.port.list_targets())
        read_only = not boxes
        if read_only:
            # Completed entries may only expose the shared count when there
            # is no active entry. They must never dispatch another sweep.
            boxes = ordered_boxes(self.port.list_targets(include_gray=True))
        if not boxes:
            raise FateError("sword_icons_not_found")
        target = boxes[0]
        if read_only:
            self.port.open_menu(target, read_only=True)
        else:
            self.port.open_menu(target)
        return target, read_only, self.read_count()

    def reconcile_pending(self, count):
        if self.pending is None:
            return
        before, previous = self.pending
        if count < before:
            self.event("input_reconciled", before=before, after=count, position=previous)
            self.cursor = previous+1
        elif self.pending_blocked:
            # A verified stamina dialog explains the unchanged count, but
            # only this fresh observation clears the attempted sweep.
            self.event("input_not_consumed", before=before, after=count,
                       position=previous, reason="stamina_required")
        else:
            if self.unresolved_stops:
                raise FateError("unchanged_free_count_after_unknown_input")
            self.pending = None
            raise FateError("free_count_no_progress")
        self.pending = None
        self.pending_blocked = False

    def finish_refill_failure(self, reason):
        # Refill failure is terminal for this run. Observe the current free
        # count once without selecting or sweeping; the hamburger ledger is
        # owned by the shared service and cannot be reconciled from this N.
        try:
            self.port.check_stop()
            self.port.return_main()
            self.port.enter_list()
            _, _, count = self.open_current_menu()
            self.reconcile_pending(count)
            self.event("stamina_failure_count_checked", remaining=count)
        except Exception as error:
            self.anomalies.append(str(error))
            self.event("stamina_failure_count_unverified", reason=str(error))
        try:
            self.port.check_stop()
            final = self.port.return_main()
        except Exception as error:
            self.anomalies.append(str(error))
            self.event("stamina_failure_return_failed", reason=str(error))
            final = "unknown"
        return self.finish("failed", reason, final)

    def finish(self, status, reason, final_state):
        result = dict(task_id="MOD-07", status=status, reason=reason, final_state=final_state,
                      reward_before=self.initial, reward_after=self.remaining,
                      free_used=None if self.initial is None or self.remaining is None else self.initial-self.remaining,
                      sweeps=None, consumption_input_attempts=self.inputs,
                      result_pages_seen=self.results, recovery_attempts=self.recoveries,
                      anomalies=self.anomalies, cursor=self.cursor,
                      outcome_uncertain=self.pending is not None,
                      stamina_refill_attempts=self.refill_attempts,
                      stamina_refill_status=self.refill_status,
                      stamina_refill_error=self.refill_error,
                      verification_basis="current_free_challenges")
        self.event("finished", **result)
        return result

    def run(self):
        needs_entry = True
        try:
            while True:
                self.port.check_stop()
                try:
                    if needs_entry:
                        self.port.return_main()
                        self.port.enter_list()
                        needs_entry = False
                    # Completion changes gold swords to gray. Always choose
                    # the first currently active icon, not a saved array index
                    # or a comparison against the initial recognition set.
                    target, read_only, count = self.open_current_menu()
                    self.reconcile_pending(count)
                    if count == 0:
                        final = self.port.return_main()
                        return self.finish("completed" if self.inputs else "skipped", "free_challenges_exhausted", final)
                    if self.mode == "preview":
                        return self.finish("previewed", "preview_no_consumption", self.port.return_main())
                    if read_only:
                        raise FateError("single_screen_exhausted_with_free_remaining")
                    self.port.select_all()
                    def before_input():
                        # Called after fresh native recognition, immediately
                        # before actual dispatch. Validation failures are not
                        # reported as consumption inputs.
                        self.pending = (count, self.cursor)
                        self.pending_blocked = False
                        self.event("sweep_input_attempt", remaining=count, position=self.cursor,
                                   target_box=target)
                        self.inputs += 1
                    try:
                        self.port.sweep(before_input)
                    except FateError as error:
                        if str(error) != "stamina_required":
                            raise
                        self.pending_blocked = self.pending is not None
                        self.anomalies.append(str(error))
                        self.event("stamina_required", remaining=count, position=self.cursor)
                        self.port.check_stop()
                        self.refill_attempts += 1
                        self.refill_status = "in_progress"
                        self.event("stamina_refill_attempt", attempt=self.refill_attempts)
                        try:
                            self.port.refill_stamina()
                        except Exception as refill_error:
                            self.refill_status = "failed"
                            self.refill_error = str(refill_error)
                            self.anomalies.append(self.refill_error)
                            self.event("stamina_refill_failed", reason=self.refill_error)
                            return self.finish_refill_failure(self.refill_error)
                        self.refill_status = "completed"
                        self.event("stamina_refill_completed", attempt=self.refill_attempts)
                        # Re-enter from a known main page and re-read N before
                        # any new selection/input. This is not a settlement
                        # or a generic page-recovery failure.
                        needs_entry = True
                        continue
                    self.results += 1
                    self.event("settlement_seen", position=self.cursor)
                    self.port.close_result()
                except (FateError, RuntimeError) as error:
                    self.anomalies.append(str(error))
                    self.event("recovering", reason=str(error), cursor=self.cursor)
                    if str(error) == "unchanged_free_count_after_unknown_input":
                        return self.finish("failed", str(error), self.port.return_main())
                    if self.recoveries >= self.max_recoveries:
                        # Even exhaustion gets a final navigation attempt.
                        return self.finish("failed", str(error), self.port.return_main())
                    self.recoveries += 1
                    needs_entry = True
        except KeyboardInterrupt:
            return self.finish("stopped", "user_stopped", "unknown")
        except Exception as error:
            self.anomalies.append(str(error))
            return self.finish("failed", str(error), "unknown")
