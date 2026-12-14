"""One queue allowance. Pending/unknown reservations continue to occupy it."""
class UnlimitedTickets:
    """No ticket stock reading, consumption accounting or module whitelist."""
    unlimited=True
    entries=()
    def require_available(self,*args):pass
    def reserve(self,*args):return None
    def commit(self,*args):pass
    def cancel_unconsumed(self,*args):pass
    def snapshot(self):return dict(policy='unlimited_untracked',limit=None,modules='all_sweep_stages',tracking=False)


class TicketBudget:
    def __init__(self,limit=0,modules=('MOD-01-05','MOD-01-08'),path=None):
        if type(limit) is not int or not 0<=limit<=99:
            raise ValueError('invalid_law_ticket_limit')
        self.limit,self.reserved=limit,0
        self.modules, self.path = tuple(modules), path
        self.entries = []
        self.save()

    def save(self):
        if self.path is not None:
            from runner.storage import atomic_json
            atomic_json(self.path,self.snapshot())

    def snapshot(self):
        return dict(limit=self.limit,modules=list(self.modules),occupied=self.reserved,
                    verified=sum(e['status']=='verified' for e in self.entries),
                    unknown=sum(e['status']=='unknown' for e in self.entries),
                    remaining=self.limit-self.reserved,entries=[dict(e) for e in self.entries])

    def require_available(self,module=None):
        if module is not None and module not in self.modules:
            raise RuntimeError('sweep_ticket_module_out_of_scope')
        if self.reserved>=self.limit:
            raise RuntimeError('law_free_sweeps_exhausted_ticket_limit_reached')

    def reserve(self,module=None,evidence=None):
        self.require_available(module)
        self.reserved+=1
        token=len(self.entries)
        self.entries.append(dict(token=token,module=module,status='unknown',before=evidence))
        self.save()
        return token

    def commit(self,token,evidence=None):
        if type(token) is not int or not 0<=token<len(self.entries) or self.entries[token]['status']!='unknown':
            raise RuntimeError('ticket_reservation_not_pending')
        self.entries[token].update(status='verified',after=evidence)
        self.save()

    def cancel_unconsumed(self,token,evidence):
        """Only a recognized blocked menu plus unchanged stock reaches here."""
        if (type(token) is not int or not 0<=token<len(self.entries)
                or self.entries[token]['status']!='unknown' or not evidence):
            raise RuntimeError('ticket_reservation_not_pending')
        self.entries[token].update(status='not_consumed',after=evidence)
        self.reserved-=1
        self.save()
