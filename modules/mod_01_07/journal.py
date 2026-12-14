"""Append-only consumption history; current game state decides later input."""
from shared.evidence import protect
import json
import os
from pathlib import Path

from .engine import TempleFailure


class TempleJournal:
    def __init__(self, path):
        self.path = Path(path)
        self.rows = []
        if self.path.exists():
            try:
                self.rows = [json.loads(line) for line in
                             self.path.read_text(encoding="utf8").splitlines()]
            except (ValueError, OSError) as error:
                raise TempleFailure("journal_invalid") from error
        pending = None
        confirmation_attempted = False
        seen_runs = set()
        seen_authorizations = set()
        for index, row in enumerate(self.rows):
            if row.get("id") != index:
                raise TempleFailure("journal_invalid")
            if row.get("event") == "reserve":
                if (row.get("task_id") != "MOD-01-07" or row.get("before") != 1
                        or type(row.get("cost")) is not int or row["cost"] <= 0
                        or type(row.get("budget")) is not int or row["budget"] < row["cost"]
                        or not row.get("resource") or not row.get("evidence")
                        or not row.get("run_id") or row["run_id"] in seen_runs
                        or not row.get("authorization_id")
                        or row["authorization_id"] in seen_authorizations):
                    raise TempleFailure("journal_invalid")
                seen_runs.add(row["run_id"])
                seen_authorizations.add(row["authorization_id"])
                pending = index
                confirmation_attempted = False
            elif row.get("event") == "confirm_attempt" and pending is not None and not confirmation_attempted:
                if row.get("reservation") != pending or not row.get("evidence"):
                    raise TempleFailure("journal_invalid")
                confirmation_attempted = True
            elif row.get("event") == "verified" and pending is not None:
                if (row.get("reservation") != pending or row.get("after") != 0
                        or not row.get("evidence")):
                    raise TempleFailure("journal_invalid")
                self.verify_target_context(self.rows[pending], row["evidence"])
                pending = None
                confirmation_attempted = False
            else:
                raise TempleFailure("journal_invalid")
        self.pending = pending
        self.confirmation_attempted = confirmation_attempted
        self.seen_runs = seen_runs
        self.seen_authorizations = seen_authorizations

    def append(self, event, **data):
        data = protect(data)
        row = dict(id=len(self.rows), event=event, **data)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("ab", buffering=0) as stream:
            raw = (json.dumps(row, ensure_ascii=False) + "\n").encode("utf8")
            if stream.write(raw) != len(raw):
                raise TempleFailure("journal_short_write")
            os.fsync(stream.fileno())
        self.rows.append(row)
        return row["id"]

    def reserve(self, run_id, resource, cost, budget, evidence, authorization_id, target_context=None):
        if (not isinstance(run_id, str) or not run_id or run_id in self.seen_runs
                or not isinstance(resource, str) or not resource
                or type(cost) is not int or type(budget) is not int
                or not 0 < cost <= budget or not evidence
                or not isinstance(authorization_id, str) or not authorization_id
                or authorization_id in self.seen_authorizations):
            raise TempleFailure("consumption_budget_or_evidence_invalid")
        token = self.append("reserve", task_id="MOD-01-07", run_id=run_id,
                            before=1, resource=resource, cost=cost,
                            budget=budget, evidence=evidence,
                            authorization_id=authorization_id, target_context=target_context)
        self.pending = token
        self.confirmation_attempted = False
        self.seen_runs.add(run_id)
        self.seen_authorizations.add(authorization_id)
        return token

    def mark_confirm_attempt(self, token, evidence):
        if (token is None or token != self.pending
                or self.confirmation_attempted or not evidence):
            raise TempleFailure("confirmation_already_attempted_or_invalid")
        self.append("confirm_attempt", reservation=token, evidence=evidence)
        self.confirmation_attempted = True

    @staticmethod
    def verify_target_context(reservation, evidence):
        context = reservation.get('target_context')
        if context is None:
            return  # historical reservations remain interpreted under their schema
        if (not isinstance(evidence,dict) or context.get('target_mode') != 'fixed'
                or context.get('level') != 70 or evidence.get('level') != 70
                or evidence.get('target_mode') != 'fixed' or evidence.get('stamina_cost') != 20
                or evidence.get('stamina_before') != context.get('stamina_before')
                or type(evidence.get('stamina_after')) is not int
                or context['stamina_before'] - evidence['stamina_after'] != 20):
            raise TempleFailure('target_or_stamina_delta_unverified')

    def commit(self, token, after, evidence):
        if (token is None or token != self.pending or not self.confirmation_attempted
                or type(after) is not int or after != 0 or not evidence):
            raise TempleFailure("consumption_verification_invalid")
        self.verify_target_context(self.rows[token], evidence)
        self.append("verified", reservation=token, after=after, evidence=evidence)
        self.pending = None
        self.confirmation_attempted = False
