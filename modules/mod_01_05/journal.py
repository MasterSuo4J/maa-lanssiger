"""Append-only production ledger; historical sampled round ledgers stay intact."""
from shared.evidence import protect
import json
import os
from pathlib import Path
from .engine import BondFailure


class BondJournal:
    def __init__(self, path):
        self.path = Path(path)
        self.rows = [json.loads(s) for s in self.path.read_text(encoding='utf8').splitlines()] if self.path.exists() else []
        self.pending = None
        for i, row in enumerate(self.rows):
            if row.get('id') != i:
                raise BondFailure('production_journal_invalid')
            if row.get('event') == 'reserve':
                self.pending = i
            elif row.get('event') == 'verified' and self.pending is not None and row.get('reservation') == self.pending:
                self.verify_delta(self.rows[self.pending]['before'], row['after'])
                self.pending = None
            else:
                raise BondFailure('production_journal_invalid')

    def require_reconciled(self):
        return self.pending

    @staticmethod
    def verify_delta(before, after):
        if (before['cost'] != 20 or after['reward'] != before['reward'] - 1
                or before['stamina'] - after['stamina'] != before['cost']):
            raise BondFailure('production_journal_delta_invalid')
        if 'tickets' in before and after.get('tickets')!=before['tickets']-1:
            raise BondFailure('production_journal_ticket_delta_invalid')

    def append(self, event, **data):
        data = protect(data)
        row = dict(id=len(self.rows), event=event, **data)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open('ab', buffering=0) as stream:
            raw = (json.dumps(row, ensure_ascii=False)+'\n').encode('utf8')
            if stream.write(raw) != len(raw):
                raise OSError('production_journal_short_write')
            os.fsync(stream.fileno())
        self.rows.append(row)
        return row['id']

    def reserve(self, before, evidence):
        self.require_reconciled()
        self.pending = self.append('reserve', before=before, cost=before['cost'], evidence=evidence)
        return self.pending

    def commit(self, token, after, evidence):
        if token is None or token != self.pending:
            raise BondFailure('production_reservation_not_pending')
        self.verify_delta(self.rows[token]['before'], after)
        self.append('verified', reservation=token, after=after, evidence=evidence)
        self.pending = None
