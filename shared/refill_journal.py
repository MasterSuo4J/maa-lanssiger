"""Daily hamburger accounting; fresh inventory replaces historical uncertainty."""
from shared.evidence import protect
import json
import os
import re
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path
from .stamina import RefillError


class RefillJournal:
    def __init__(self,path,run_id='',plan_hash='',clock=None):
        self.path,self.run_id,self.plan_hash=Path(path),run_id,plan_hash
        self.clock=clock or (lambda:datetime.now(ZoneInfo('Asia/Shanghai')))
        self.rows=[json.loads(s) for s in self.path.read_text(encoding='utf8').splitlines()] if self.path.exists() else []
        self.pending=None
        self.unknown_history=[]
        for i,row in enumerate(self.rows):
            if row.get('id')!=i:
                raise RefillError('refill_journal_invalid')
            if row.get('event')=='reserve' and self.pending is None:
                self.pending=i
            elif row.get('event')=='verified' and self.pending is not None and row.get('reservation')==self.pending:
                self.verify_delta(self.rows[self.pending]['before'],row['after'])
                self.pending=None
            elif row.get('event')=='released_unknown' and row.get('reservation')==self.pending and self.pending is not None:
                self.validate_release(row)
                self.unknown_history.append(self.pending)
                self.pending=None
            elif row.get('event')=='inventory_observation' and row.get('reservation')==self.pending and self.pending is not None:
                if not isinstance(row.get('observed'),dict) or type(row['observed'].get('inventory')) is not int:
                    raise RefillError('refill_inventory_observation_invalid')
                self.unknown_history.append(self.pending)
                self.pending=None
            else:
                raise RefillError('refill_journal_invalid')

    def require_reconciled(self):
        return self.pending

    def observe_inventory(self,current):
        if self.pending is None:return
        token=self.pending
        # A fresh menu establishes the next input's inventory. Even a matching
        # historical delta alone does not invent an old item-use receipt.
        self.append('inventory_observation',reservation=token,observed=current,outcome='unknown')
        self.unknown_history.append(token);self.pending=None

    @staticmethod
    def validate_release(row):
        authorization=row.get('authorization',{})
        if (not isinstance(authorization,dict) or row.get('outcome')!='unknown' or not row.get('evidence')
                or not all(authorization.get(k) for k in ('user_text','authorized_at','scope'))):
            raise RefillError('refill_unknown_release_requires_user_authorization_and_evidence')

    def release_unknown(self,token,authorization,evidence):
        if token is None or token!=self.pending:
            raise RefillError('refill_reservation_not_pending')
        row=dict(reservation=token,outcome='unknown',authorization=authorization,evidence=evidence)
        self.validate_release(row)
        self.append('released_unknown',**row)
        self.unknown_history.append(token)
        self.pending=None

    @staticmethod
    def verify_delta(before,after):
        if (after['inventory']!=before['inventory']-1
                or before['quantity']!=1 or before['item']!='hamburger' or before['extra_resource']
                or after['quantity']!=1 or after['item']!='hamburger' or after['extra_resource']
                or after['gain']!=before['gain'] or before['gain']<=0):
            raise RefillError('refill_journal_delta_invalid')

    def append(self,event,**values):
        values = protect(values)
        row=dict(id=len(self.rows),event=event,run_id=self.run_id,plan_hash=self.plan_hash,**values)
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.path.open('ab',buffering=0) as stream:
            raw=(json.dumps(row,ensure_ascii=False)+'\n').encode('utf8')
            if stream.write(raw)!=len(raw):
                raise OSError('refill_journal_short_write')
            os.fsync(stream.fileno())
        self.rows.append(row)
        return row['id']

    def reserve(self,kind,**values):
        if kind!='hamburger':
            raise RefillError('hamburger_only_no_purchase')
        from framework_runtime import DeviceLease
        accounting_lock=DeviceLease(self.path.parent,'daily-hamburger-budget')
        try:
            fresh=RefillJournal(self.path,self.run_id,self.plan_hash,self.clock)
            fresh.observe_inventory(values['before'])
            self.rows,self.pending,self.unknown_history=fresh.rows,fresh.pending,fresh.unknown_history
            if self.daily_status()['remaining']<1:
                raise RefillError('hamburger_daily_limit_reached')
            self.pending=self.append('reserve',kind=kind,reserved_at=self.clock().isoformat(),**values)
        finally:accounting_lock.close()
        return self.pending

    def daily_status(self):
        today=self.clock().astimezone(ZoneInfo('Asia/Shanghai')).date().isoformat()
        def day(row):
            if row.get('reserved_at'):
                return datetime.fromisoformat(row['reserved_at']).astimezone(ZoneInfo('Asia/Shanghai')).date().isoformat()
            match=re.search(r'(20\d{6})',row.get('run_id',''))
            if match:
                stamp=match[1];return f'{stamp[:4]}-{stamp[4:6]}-{stamp[6:]}'
            release=next((r for r in self.rows if r.get('reservation')==row['id'] and r.get('event')=='released_unknown'),None)
            stamp=(release or {}).get('authorization',{}).get('authorized_at')
            return datetime.fromisoformat(stamp).date().isoformat() if stamp else today
        used=sum(1 for r in self.rows if r.get('event')=='reserve' and day(r)==today)
        return dict(date=today,timezone='Asia/Shanghai',limit=20,occupied=used,remaining=max(0,20-used),pending=self.pending)

    def verify(self,token,after,evidence=None):
        if token is None or token!=self.pending:
            raise RefillError('refill_reservation_not_pending')
        self.verify_delta(self.rows[token]['before'],after)
        extra=dict(evidence=evidence) if evidence is not None else {}
        self.append('verified',reservation=token,after=after,**extra)
        self.pending=None
