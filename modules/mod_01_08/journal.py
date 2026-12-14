"""Preserve original law ledger, including its first uncertain reservation."""
from shared.evidence import protect
import json
import os
from pathlib import Path
from uuid import uuid4
from .engine import PathFailure


class PathJournal:
    def __init__(self,path):
        self.path=Path(path)
        self.rows=[json.loads(line) for line in self.path.read_text(encoding='utf8').splitlines()] if self.path.exists() else []
        reserved,settled,released={},set(),set()
        for row in self.rows:
            event=row.get('event')
            if event=='reserve':
                key=row.get('run_id')
                if not key or key in reserved:
                    raise PathFailure('law_journal_invalid')
                reserved[key]=row
            elif event=='settled':
                key=row.get('run_id')
                if key not in reserved or key in settled or key in released:
                    raise PathFailure('law_journal_invalid')
                if reserved[key].get('schema_version')==2:
                    self.verify_delta(reserved[key]['before'],row['after'])
                settled.add(key)
            elif event=='released_unknown':
                key=row.get('run_id')
                if key not in reserved or key in settled or key in released:
                    raise PathFailure('law_journal_invalid_unknown_release')
                self.validate_release(row)
                released.add(key)
            elif event not in ('confirm_input','uncertain','reconcile_observation'):
                raise PathFailure('law_journal_unknown_event')
        self.pending={key:row for key,row in reserved.items() if key not in settled|released}
        self.unknown_history={key:reserved[key] for key in released}

    @staticmethod
    def validate_release(row):
        authorization=row.get('authorization',{})
        if (not isinstance(authorization,dict) or row.get('outcome')!='unknown' or not row.get('evidence')
                or not all(authorization.get(k) for k in ('user_text','authorized_at','scope'))):
            raise PathFailure('law_unknown_release_requires_user_authorization_and_evidence')

    def release_unknown(self,key,authorization,evidence):
        if key not in self.pending:
            raise PathFailure('law_reservation_not_pending')
        row=dict(run_id=key,outcome='unknown',authorization=authorization,evidence=evidence)
        self.validate_release(row)
        self.append('released_unknown',**row)
        self.unknown_history[key]=self.pending.pop(key)

    def require_reconciled(self):
        return self.pending

    def append(self,event,**data):
        data = protect(data)
        row=dict(event=event,**data)
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.path.open('ab',buffering=0) as stream:
            raw=(json.dumps(row,ensure_ascii=False)+'\n').encode('utf8')
            if stream.write(raw)!=len(raw):
                raise OSError('law_journal_short_write')
            os.fsync(stream.fileno())
        self.rows.append(row)

    @staticmethod
    def verify_delta(before,after):
        if (after['total']!=before['total'] or after['reward']!=before['reward']-1
                or before['stamina']-after['stamina']!=20):
            raise PathFailure('law_reward_or_stamina_delta_unverified')
        if 'tickets' in before and after.get('tickets')!=before['tickets']-1:
            raise PathFailure('law_ticket_delta_unverified')

    def reserve(self,run_id,stage,before,evidence,tickets=None,target_binding=None):
        self.require_reconciled()
        if before['reward']<1 or before['stamina']<20 or not stage or not evidence:
            raise PathFailure('law_reservation_context_invalid')
        key=run_id+'-'+uuid4().hex[:12]
        before=dict(before)
        if tickets is not None:
            if type(tickets) is not int or tickets<1:raise PathFailure('law_ticket_inventory_invalid')
            before['tickets']=tickets
        row=dict(schema_version=2,run_id=key,ui_run_id=run_id,stage=stage,before=before,evidence=evidence,target_binding=target_binding)
        self.append('reserve',**row)
        self.pending[key]=row
        return key

    def commit(self,token,after,evidence):
        if token not in self.pending:
            raise PathFailure('law_reservation_not_pending')
        self.verify_delta(self.pending[token]['before'],after)
        self.append('settled',run_id=token,after=after,evidence=evidence)
        del self.pending[token]
