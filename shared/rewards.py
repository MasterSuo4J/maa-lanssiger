"""Daily reward progress is the settlement criterion for normal sweeps."""
DAILY_REWARD = 'daily_reward'


def reward_progress(before, after, total=None, after_total=None):
    """A known decreasing daily counter, including a directly observed zero.

    No stamina observation participates. An unchanged/unreadable counter does
    not justify another consuming input. Request limits still bound attempts.
    """
    if type(before) is not int or type(after) is not int or not 0 <= after < before:
        return False
    if total is not None:
        if type(total) is not int or total not in (1, 2, 3) or before > total:
            return False
        if after_total is not None and (type(after_total) is not int or after_total != total):
            return False
    return True
