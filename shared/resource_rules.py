"""Current global resource rule, independent of legacy preset limits."""
from dataclasses import asdict,dataclass

SWEEP_MODULES=tuple(f'MOD-01-{n:02d}' for n in (1,2,3,4,5,7,8))
RESOURCE_MODE='daily_auto_v1'


@dataclass(frozen=True)
class ResourceRules:
    mode:str=RESOURCE_MODE
    auto_refill:bool=True
    hamburgers_per_refill:int=1
    hamburger_daily_limit:int=20
    sweep_tickets:str='unlimited_untracked'
    sweep_ticket_modules:tuple=SWEEP_MODULES
    timezone:str='Asia/Shanghai'

    def to_dict(self):
        result=asdict(self);result['sweep_ticket_modules']=list(self.sweep_ticket_modules)
        return result


RULES=ResourceRules()
