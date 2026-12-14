"""Claim history; a freshly observed available button permits a new attempt."""
from shared.evidence import protect
import json
import os
from pathlib import Path

from .engine import PolarFailure


class ClaimJournal:
    def __init__(self, path):
        self.path = Path(path)

    def reserve(self, run_id, evidence):
        evidence = protect(evidence)
        # The shared Navigator lease serializes all live callers.
        if self.path.exists():
            try:
                rows = [json.loads(line) for line in self.path.read_text(
                    encoding="utf8").splitlines()]
            except (ValueError, OSError) as error:
                raise PolarFailure("claim_journal_unreadable_no_retry") from error
            pending = None
            for row in rows:
                if not isinstance(row, dict):
                    raise PolarFailure("claim_journal_invalid_no_retry")
                if row.get("event") == "claim_reserved":
                    pending = row.get("run_id")
                    if not pending:
                        raise PolarFailure("claim_journal_invalid_no_retry")
                elif row.get("event") == "claim_verified" and pending and row.get("run_id") == pending:
                    pending = None
                else:
                    raise PolarFailure("claim_journal_invalid_no_retry")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        token = dict(event="claim_reserved", run_id=run_id, evidence=evidence)
        with self.path.open("a", encoding="utf8") as stream:
            stream.write(json.dumps(token, ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        return token

    def settle(self, token, evidence):
        evidence = protect(evidence)
        with self.path.open("a", encoding="utf8") as stream:
            stream.write(json.dumps(dict(event="claim_verified", run_id=token["run_id"],
                                         evidence=evidence), ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
