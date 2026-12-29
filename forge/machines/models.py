"""What the final answer of a model's client program says about the model: it works, is used up for a while, or needs a person.

Only fixed fields count, never text that a model or a tool wrote. Pure, like the rules in allocate.py.
"""
STEPS = (300, 900, 3600)         # used up, and nobody says until when
BUSY = (60, 120, 300, 900)       # the service itself has trouble
LONGEST = 8 * 86400              # a weekly limit; anything longer is a mistake


def learn(status, before=0, resets_at=None, retry_after=None, now=0):
    """The report for the work engine: {'state', 'seconds'}, or None when the error is not about the model.

    status      the HTTP number of the last answer; 200 for a good one
    before      how many times in a row this model already failed the same way
    resets_at   when the service says that the limit ends; retry_after: in how many seconds
    """
    if status == 200:
        return {'state': 'ok', 'seconds': 0}
    if status in (401, 403):               # one refusal can be a sign-in that is just being renewed
        return {'state': 'signed out', 'seconds': 0} if before else {'state': 'limit', 'seconds': 60}
    if status == 429:
        steps = STEPS
    elif status in (500, 502, 503, 504, 529):
        steps = BUSY
    else:
        return None
    said = resets_at - now + 30 if resets_at is not None else retry_after
    if said is not None and 0 < said <= LONGEST:
        return {'state': 'limit', 'seconds': max(60, round(said))}
    return {'state': 'limit', 'seconds': steps[min(before, len(steps) - 1)]}
