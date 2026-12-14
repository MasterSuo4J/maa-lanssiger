"""Task-local durable reservations; shared device lease serializes writers."""
from shared.evidence import protect
from dataclasses import asdict
import json
import os
from pathlib import Path

from .engine import TrialFailure


class Journal:
    def __init__(self, path):
        self.path = Path(path)
        self.rows = []
        if self.path.exists():
            self.rows = [json.loads(line) for line in self.path.read_text(encoding="utf8").splitlines()]
        pending = None
        for index, row in enumerate(self.rows):
            if row.get("id") != index:
                raise TrialFailure("journal_invalid")
            if row.get("event") == "reserve":
                pending = index
            elif row.get("event") == "verified" and pending is not None and row.get("reservation") == pending:
                self.verify_delta(self.rows[pending], row["after"])
                pending = None
            else:
                raise TrialFailure("journal_invalid")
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
                raise TrialFailure("journal_short_write")
            os.fsync(stream.fileno())
        self.rows.append(row)
        return row["id"]

    def reserve(self, before, cost, evidence, target_context=None):
        self.require_reconciled()
        self.pending = self.append("reserve", before=asdict(before), cost=cost, evidence=evidence, target_context=target_context)
        return self.pending

    @staticmethod
    def verify_delta(reservation, after):
        before = reservation["before"]
        if (after["reward"]["total"] != before["reward"]["total"]
                or after["reward"]["remaining"] != before["reward"]["remaining"] - 1
                or before["stamina"] - after["stamina"] != reservation["cost"]):
            raise TrialFailure("journal_delta_invalid")

    def commit(self, token, after, evidence):
        if token != self.pending or token is None:
            raise TrialFailure("reservation_not_pending")
        value = asdict(after)
        self.verify_delta(self.rows[token], value)
        self.append("verified", reservation=token, after=value, evidence=evidence)
        self.pending = None
