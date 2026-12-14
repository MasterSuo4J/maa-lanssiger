"""Append-only daily confirmations and weekly gray-button observations."""
from shared.evidence import protect
from datetime import datetime
import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo

from .engine import TrialFailure
from .cycle import classify, validate


class ConfirmationJournal:
    def __init__(self, path):
        self.path = Path(path)

    def require_unused(self):
        return self.history()

    def reconciled_runs(self):
        records, pending = self.history()
        return [(r['reservation']['run_id'], r['outcome']) for r in records]

    def history(self):
        if not self.path.exists():
            self.gray_cycles=[]
            return [], None
        try:
            rows=[json.loads(line) for line in self.path.read_text(encoding='utf8').splitlines()]
        except (OSError,ValueError) as error:
            raise TrialFailure('confirmation_journal_invalid_no_input') from error
        pending=None
        settled=[]
        seen=set()
        self.gray_cycles=[]
        for row in rows:
            if not isinstance(row,dict):
                raise TrialFailure('confirmation_journal_invalid_no_input')
            if (row.get('event')=='cycle_gray_observed'
                    and self.has_evidence(row.get('evidence'))):
                validate(row.get('cycle'))
                self.gray_cycles.append(row['cycle'])
            elif (row.get('event')=='confirmation_reserved'
                    and isinstance(row.get('run_id'),str) and row['run_id']
                    and row['run_id'] not in seen and self.has_evidence(row.get('evidence'))):
                if 'cycle' in row:
                    validate(row['cycle'])
                pending=row
                seen.add(row['run_id'])
            elif (row.get('event')=='confirmation_observed' and pending is not None
                  and row.get('run_id')==pending['run_id'] and self.has_evidence(row.get('evidence'))
                  and row.get('outcome') in ('success_assumed_by_user_rule','insufficient_cancelled')):
                settled.append(dict(reservation=pending,outcome=row['outcome']))
                pending=None
            else:
                raise TrialFailure('confirmation_journal_invalid_no_input')
        if not rows:
            raise TrialFailure('confirmation_journal_invalid_no_input')
        return settled, pending

    @staticmethod
    def has_evidence(value):
        return isinstance(value,list) and bool(value) and all(isinstance(p,str) and p for p in value)

    def cycle_state(self, current, baseline, source_run, *, include_gray=True):
        validate(current); validate(baseline)
        records,pending=self.history()
        if not records and not self.gray_cycles:
            raise TrialFailure('cycle_confirmation_receipt_missing_no_input')
        same_day=False
        for record in records:
            reservation=record['reservation']
            previous=reservation.get('cycle')
            if previous is None and reservation['run_id']==source_run:
                previous=baseline  # Read-only bridge for the original 2026-10-29 receipt.
            if previous is None:
                raise TrialFailure('cycle_history_unmapped_no_input')
            state=classify(previous,current)
            if state=='unknown':
                raise TrialFailure('cycle_unknown_no_input')
            if state=='same_cycle':
                today=datetime.fromisoformat(current['observed_at']).astimezone(ZoneInfo('Asia/Shanghai')).date()
                day=datetime.fromisoformat(previous['observed_at']).astimezone(ZoneInfo('Asia/Shanghai')).date()
                same_day=same_day or (today==day and record['outcome']=='success_assumed_by_user_rule')
        if include_gray:
            for previous in self.gray_cycles:
                state=classify(previous,current)
                if state=='same_cycle':
                    return 'gray_recorded_this_cycle'
                if state!='new_cycle':
                    raise TrialFailure('cycle_unknown_no_input')
        return 'already_attempted_today' if same_day else 'daily_available'

    def record_gray(self, current, baseline, source_run, evidence):
        evidence = protect(evidence)
        try:state=self.cycle_state(current,baseline,source_run)
        except TrialFailure:state='daily_available'
        if state!='gray_recorded_this_cycle':
            if not self.has_evidence(evidence):
                raise TrialFailure('gray_evidence_required')
            self.append(dict(event='cycle_gray_observed',cycle=dict(current),evidence=list(evidence)))

    def append(self, row):
        row = protect(row)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        row = dict(row, time=datetime.now(ZoneInfo('Asia/Shanghai')).isoformat())
        with self.path.open('a', encoding='utf8') as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + '\n')
            stream.flush()
            os.fsync(stream.fileno())

    def reserve(self, run_id, evidence, *, cycle=None, baseline=None, source_run=None):
        evidence = protect(evidence)
        # All live entry points hold the common DeviceLease at this point.
        if cycle is None:
            self.require_unused()  # Legacy sampler cannot bypass the cycle policy.
        else:
            validate(cycle)  # live button/confirmation determines availability
            # The caller has observed an available button. A past gray observation
            # cannot override a successful confirmation from today.
            try:state=self.cycle_state(cycle,baseline,source_run,include_gray=False)
            except TrialFailure:state='daily_available'
            if state=='already_attempted_today':
                raise TrialFailure('daily_confirmation_already_completed')
        records,pending=self.history()
        if (not run_id or any(r['reservation']['run_id']==run_id for r in records)
                or not self.has_evidence(evidence)):
            raise TrialFailure('invalid_confirmation_reservation')
        token = dict(run_id=run_id, event='confirmation_reserved', evidence=list(evidence))
        if cycle is not None:
            token['cycle']=dict(cycle)
        self.append(token)
        self.token = token
        return token

    def pending(self):
        _,pending=self.history()
        if pending is None:
            raise TrialFailure('no_unique_pending_confirmation_no_input')
        self.token = pending
        return self.token

    def settle(self, token, outcome, evidence):
        evidence = protect(evidence)
        _,pending=self.history()
        if (token is not getattr(self, 'token', None) or pending is None
                or pending['run_id']!=token['run_id']
                or outcome not in ('success_assumed_by_user_rule','insufficient_cancelled')
                or not self.has_evidence(evidence)):
            raise TrialFailure('invalid_confirmation_reservation')
        self.append(dict(event='confirmation_observed', run_id=token['run_id'],
                         outcome=outcome, evidence=list(evidence)))
