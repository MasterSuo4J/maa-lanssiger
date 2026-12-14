"""Compare visible reset deadlines; a calendar day is never a cycle key."""
from datetime import datetime, timedelta
import re
from .engine import TrialFailure


def observation(text, observed_at, evidence):
    match=re.fullmatch(r'\s*(?:距离重置时间\s*[：:]\s*)?(?:(\d+)天\s*)?(?:(\d+)小时\s*)?(?:(\d+)分(?:钟)?)?\s*',text)
    if not match or not any(match.groups()) or not evidence:
        raise TrialFailure('reset_countdown_unreadable')
    days,hours,minutes=match.groups()
    days=int(days or 0);hours=int(hours or 0)
    minute_precision=minutes is not None
    minutes=int(minutes or 0)
    if not 0<=days<=7 or not 0<=hours<24 or not 0<=minutes<60:
        raise TrialFailure('reset_countdown_out_of_range')
    stamp=datetime.fromisoformat(observed_at)
    if stamp.tzinfo is None:
        raise TrialFailure('reset_observation_timezone_required')
    # The last day displays hours/minutes. Keep its observed precision rather
    # than requiring a missing day field or inventing an exact reset time.
    remaining=timedelta(days=days,hours=hours,minutes=minutes)
    precision=timedelta(minutes=1) if minute_precision else timedelta(hours=1)
    lower=stamp+remaining-timedelta(minutes=1)
    upper=stamp+remaining+precision+timedelta(minutes=1)
    return dict(observed_at=observed_at,text=text,evidence=evidence,
                reset_lower=lower.isoformat(),reset_upper=upper.isoformat())


def validate(value):
    """Reject malformed or edited intervals rather than inferring a cycle."""
    try:
        expected=observation(value['text'],value['observed_at'],value['evidence'])
        if any(value[key]!=expected[key] for key in ('reset_lower','reset_upper')):
            raise ValueError('interval does not match countdown')
        return value
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        raise TrialFailure('cycle_observation_invalid_no_input') from error


def classify(previous,current):
    validate(previous); validate(current)
    pl,pu=(datetime.fromisoformat(previous[k]) for k in ('reset_lower','reset_upper'))
    cl,cu=(datetime.fromisoformat(current[k]) for k in ('reset_lower','reset_upper'))
    now=datetime.fromisoformat(current['observed_at'])
    if now<datetime.fromisoformat(previous['observed_at']):
        return 'unknown'
    if max(pl,cl)<=min(pu,cu) and now<min(pu,cu):
        return 'same_cycle'
    if now>pu and cl>pu and cl>now:
        return 'new_cycle'
    return 'unknown'
