"""Append-only reservations; fresh game rewards decide new sweep attempts."""
from shared.evidence import protect
import json
import os
from pathlib import Path

from .engine import TreasureFailure


class Journal:
    def __init__(self, path):
        self.path = Path(path)
        self.rows = []
        if self.path.exists():
            self.rows = [json.loads(line) for line in self.path.read_text(encoding="utf8").splitlines()]
        pending = None
        reviewed = False
        for index, row in enumerate(self.rows):
            if row.get("id") != index:
                raise TreasureFailure("journal_invalid")
            if row.get("event") == "reserve":
                pending = index
                reviewed = False
            elif (row.get("event") == "review" and pending is not None
                  and row.get("reservation") == pending
                  and row.get("observed_reward") == self.rows[pending]["before"]
                  and row.get("evidence")):
                # A fresh unchanged display is evidence, but it does not
                # prove a disconnected server applied no other side effect.
                reviewed = True
            elif (row.get("event") == "resolved_no_decrement" and pending is not None
                  and row.get("reservation") == pending and reviewed
                  and row.get("observed_reward") == self.rows[pending]["before"]
                  and row.get("evidence") and row.get("authorization")):
                pending = None
                reviewed = False
            elif row.get("event") == "verified" and pending is not None and row.get("reservation") == pending:
                self.verify_delta(self.rows[pending], row["after"])
                pending = None
                reviewed = False
            else:
                raise TreasureFailure("journal_invalid")
        self.pending = pending

    def require_reconciled(self):
        return self.pending

    def append(self, event, **data):
        data = protect(data)
        row = dict(id=len(self.rows), event=event, **data)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("ab", buffering=0) as stream:
            raw = (json.dumps(row, ensure_ascii=False) + "\n").encode("utf8")
            if stream.write(raw) != len(raw):
                raise TreasureFailure("journal_short_write")
            os.fsync(stream.fileno())
        self.rows.append(row)
        return row["id"]

    def reserve(self, before, evidence):
        self.require_reconciled()
        if type(before) is not int or before <= 0:
            raise TreasureFailure("reservation_reward_invalid")
        self.pending = self.append("reserve", before=before, evidence=evidence)
        return self.pending

    @staticmethod
    def verify_delta(reservation, after):
        before = reservation["before"]
        if type(after) is not int or not 0 <= after < before:
            raise TreasureFailure("journal_delta_invalid")

    def commit(self, token, after, evidence):
        if token != self.pending or token is None:
            raise TreasureFailure("reservation_not_pending")
        self.verify_delta(self.rows[token], after)
        self.append("verified", reservation=token, after=after, evidence=evidence)
        self.pending = None

    def review_unchanged(self, token, observed_reward, evidence):
        if (token != self.pending or token is None
                or observed_reward != self.rows[token]["before"] or not evidence):
            raise TreasureFailure("review_evidence_invalid")
        self.append("review", reservation=token, observed_reward=observed_reward,
                    evidence=evidence)

    def resolve_no_decrement(self, token, observed_reward, evidence, authorization):
        if (token != self.pending or token is None
                or observed_reward != self.rows[token]["before"]
                or not evidence or not authorization
                or not any(row.get("event") == "review" and row.get("reservation") == token
                           for row in self.rows)):
            raise TreasureFailure("no_decrement_resolution_invalid")
        self.append("resolved_no_decrement", reservation=token,
                    observed_reward=observed_reward, evidence=evidence,
                    authorization=authorization)
        self.pending = None
