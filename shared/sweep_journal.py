"""Append-only batches and current reward observations; history is not a lock."""
from shared.evidence import protect
import json
import os
from pathlib import Path


class SweepJournal:
    def __init__(self, path, *, reward_max=3):
        if type(reward_max) is not int or reward_max < 1:
            raise ValueError('batch_reward_range_invalid')
        self.reward_max = reward_max
        self.path = Path(path)
        self.rows = [json.loads(s) for s in self.path.read_text(encoding='utf-8').splitlines()] if self.path.exists() else []
        self.pending = None
        self.attempts = self.seen = self.blocked = 0
        for index,row in enumerate(self.rows):
            if row.get('id') != index:
                raise ValueError('batch_journal_invalid')
            event = row.get('event')
            if event == 'reserve' and self.pending is None:
                before=row.get('before',{});count=row.get('count')
                # Older journals may record settlement-only checks without a reward count.
                legacy=row.get('verification_basis')=='selected_stage_settlements'
                if (not self.valid_count(before,count,legacy)
                        or not row.get('run_id') or not row.get('plan_hash')):
                    raise ValueError('batch_reservation_invalid')
                self.pending=index;self.attempts=self.seen=self.blocked=0
            elif event in ('attempt','result_seen','blocked_menu') and row.get('reservation') == self.pending and self.pending is not None:
                if event=='attempt':
                    if self.attempts-self.blocked != self.seen or self.seen>=self.rows[self.pending]['count']:
                        raise ValueError('batch_attempt_order_invalid')
                    self.attempts+=1
                elif self.attempts-self.blocked != self.seen+1:
                    raise ValueError('batch_result_order_invalid')
                elif event=='result_seen':self.seen+=1
                else:self.blocked+=1
            elif event=='verified' and self.pending is not None and row.get('reservation')==self.pending:
                self.validate_finish(self.rows[self.pending],row,self.attempts,self.seen,self.blocked)
                self.pending=None
            elif event=='reward_observation' and self.pending is not None and row.get('reservation')==self.pending:
                self.validate_observation(row)
                self.pending=None
            else:
                raise ValueError('batch_journal_event_invalid')

    @staticmethod
    def validate_finish(reservation, row, attempts, seen, blocked):
        if reservation.get('verification_basis')=='selected_stage_settlements':
            if (row.get('verification_basis')!='selected_stage_settlements' or not row.get('evidence')
                    or row.get('count')!=seen or attempts-blocked!=seen or seen!=reservation['count']
                    or row.get('after') is not None):
                raise ValueError('batch_settlements_unverified')
            return
        before=reservation['before'];after=row.get('after',{})
        remaining=after.get('remaining')
        if (row.get('verification_basis')!='daily_reward_batch' or not row.get('evidence')
                or row.get('count')!=seen or attempts-blocked!=seen
                or type(remaining) is not int or remaining<0
                or after.get('total')!=before.get('total')
                or (seen and remaining!=0 and remaining!=before['remaining']-seen)
                or (not seen and remaining!=before['remaining'])):
            raise ValueError('batch_reward_unverified')

    def append(self,event,**data):
        data = protect(data)
        row=dict(id=len(self.rows),event=event,**data)
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.path.open('ab',buffering=0) as stream:
            raw=(json.dumps(row,ensure_ascii=False)+'\n').encode('utf-8')
            if stream.write(raw)!=len(raw):raise OSError('batch_journal_short_write')
            os.fsync(stream.fileno())
        self.rows.append(row)
        return row['id']

    def valid_count(self,before,count,legacy=False):
        if type(count) is not int or not 1<=count<=3:
            return False
        if before is None:
            return legacy
        if not isinstance(before,dict):
            return False
        remaining,total=before.get('remaining'),before.get('total')
        return (type(remaining) is int and (0 if legacy else count)<=remaining<=self.reward_max
                and total in (None,1,2,3) and (total is None or remaining<=total))

    def reserve(self,run_id,plan_hash,before,count,target,evidence):
        if self.pending is not None:
            self.observe(before,evidence,reason='fresh_run')
        if not self.valid_count(before,count):
            raise ValueError('batch_count_invalid')
        self.pending=self.append('reserve',run_id=run_id,plan_hash=plan_hash,before=before,count=count,
                                 target=target,evidence=evidence)
        self.attempts=self.seen=self.blocked=0
        return self.pending

    def validate_observation(self,row):
        after=row.get('after',{})
        if (not row.get('evidence') or type(after.get('remaining')) is not int
                or not 0<=after['remaining']<=self.reward_max or after.get('total') not in (None,1,2,3)):
            raise ValueError('batch_reward_observation_invalid')

    def observe(self,after,evidence,reason='unknown_result'):
        """Record the current reward without inventing a historical receipt."""
        if self.pending is None:return
        row=dict(reservation=self.pending,after=after,evidence=evidence,reason=reason,
                 historical_outcome='unverified',verification_basis='current_daily_reward')
        self.validate_observation(row)
        self.append('reward_observation',**row)
        self.pending=None

    def attempt(self):
        if (self.pending is None or self.attempts-self.blocked!=self.seen
                or self.seen>=self.rows[self.pending]['count']):
            raise RuntimeError('batch_attempt_not_ready')
        self.append('attempt',reservation=self.pending,index=self.seen)
        self.attempts+=1

    def result_seen(self,evidence):
        if self.pending is None or self.attempts-self.blocked!=self.seen+1:
            raise RuntimeError('batch_result_not_ready')
        self.append('result_seen',reservation=self.pending,evidence=evidence)
        self.seen+=1

    def blocked_menu(self,evidence):
        if self.pending is None or self.attempts-self.blocked!=self.seen+1:
            raise RuntimeError('batch_menu_not_ready')
        self.append('blocked_menu',reservation=self.pending,evidence=evidence)
        self.blocked+=1

    def commit(self,after,evidence):
        if self.pending is None:raise RuntimeError('batch_not_pending')
        row=dict(reservation=self.pending,after=after,count=self.seen,evidence=evidence,
                 verification_basis='daily_reward_batch')
        self.validate_finish(self.rows[self.pending],row,self.attempts,self.seen,self.blocked)
        self.append('verified',**row)
        self.pending=None
