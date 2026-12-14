"""Classify saved/live Maa frames; a closed resource overlay is not a page.

Foreground anchors are mutually exclusive. A settlement after a blocked input
cannot establish a new result and is deliberately never a recovery entrance.
"""
from dataclasses import dataclass
# Preserve the runner API; menu reopening and sweep recovery share classifiers.
from shared.refill_context import template, landing_selectors, classify_landing


@dataclass
class RefillRecovery:
    journal: object
    reservation: int | None
    completed: int
    remaining: int
    operation: str
    stage: str
    level: int | None
    landing: str
    hamburger_reservation: int
    ready: bool = False

    def validate(self, stage, level):
        j = self.journal
        if (stage != self.stage or level != self.level or j.pending != self.reservation
                or (j.pending is not None and (
                    j.seen != self.completed or j.attempts-j.blocked != j.seen
                    or j.rows[j.pending]['count']-j.seen != self.remaining))):
            raise RuntimeError('refill_recovery_batch_changed_no_retry')
