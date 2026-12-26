"""Read-only resource presentation; never repairs or releases business entries."""
from .audit import rows


def refill_rows(root):
    return rows(root / 'runs/shared_stamina/consumption.jsonl')


def row_resources(root, refill_start, ticket_budget, ticket_start, raw=None, *, run_id=None):
    try:
        records = refill_rows(root)
    except (ValueError,OSError,KeyError,TypeError) as error:
        return dict(hamburgers_verified=None,stamina_gained=None,hamburgers_unknown=None,
                    sweep_stamina_verified=(raw or {}).get('verified_stamina_spent'),natural_recovery=None,
                    tickets_verified=None,tickets_unknown=None,error='资源记录无法读取：'+str(error),
                    sources=[str(root/'runs/shared_stamina/consumption.jsonl')])
    # The ledger counts every device for today's quota. A row belongs only
    # to this run, even if another queue appended entries in the meantime.
    recent = [r for r in records[refill_start:] if run_id is None or r.get('run_id') == run_id]
    reserved = {r['id']: r for r in recent if r.get('event') == 'reserve'}
    verified = [r for r in recent if r.get('event') == 'verified' and r.get('reservation') in reserved]
    settled = {r['reservation'] for r in verified}
    ticket_entries = ticket_budget.entries[ticket_start:] if ticket_budget else []
    raw = raw or {}
    unlimited=getattr(ticket_budget,'unlimited',False)
    gains=[(reserved[r['reservation']]['before'].get('stamina'),r['after'].get('stamina')) for r in verified]
    measured_gains=(sum(a-b for b,a in gains) if all(type(b) is int and type(a) is int for b,a in gains) else None)
    return dict(hamburgers_verified=len(verified),
                stamina_gained=measured_gains,
                stamina_gained_estimated=sum(reserved[r['reservation']]['before'].get('gain',50) for r in verified),
                hamburgers_unknown=len(set(reserved)-settled),
                sweep_stamina_verified=raw.get('verified_stamina_spent'),
                sweep_stamina_estimated=raw.get('stamina_cost_estimated'),
                natural_recovery=raw.get('natural_recovery'),
                tickets_verified=None if unlimited else sum(r['status']=='verified' for r in ticket_entries),
                tickets_unknown=None if unlimited else sum(r['status']=='unknown' for r in ticket_entries),
                ticket_usage_tracked=not unlimited,
                hamburger_daily_status=refill_daily_status(root),
                sources=[str(root/'runs/shared_stamina/consumption.jsonl')] if recent else [])


def refill_daily_status(root):
    from shared.refill_journal import RefillJournal
    try:return RefillJournal(root/'runs/shared_stamina/consumption.jsonl').daily_status()
    except (OSError,ValueError,KeyError,TypeError,RuntimeError) as error:
        return dict(limit=20,occupied=None,remaining=None,error=str(error))


def historical_records(root):
    records = []
    for name in ('runs/mod_01_08/consumption.jsonl', 'runs/shared_stamina/consumption.jsonl'):
        try:
            for r in rows(root/name):
                if r.get('event') == 'released_unknown':
                    records.append(dict(kind='历史结果未知，未核销',path=str(root/name),
                                        reservation=r.get('reservation',r.get('run_id')),
                                        source=r))
        except (ValueError, OSError) as error:
            records.append(dict(kind='账本读取失败', path=str(root/name), error=str(error)))
    return records


def history_text(root):
    lines = ['本机历史记录仅供追溯，任务按当前游戏状态执行。']
    links = []
    for entry in historical_records(root):
        detail = entry.get('error') or f"预约 {entry.get('reservation', '未知')}"
        lines.append(f"{entry['kind']} · {detail} · {entry['path']}")
        links.append(root / entry['path'])
    if not links:
        lines.append('暂无历史未知记录。')
    return '\n'.join(lines), links
