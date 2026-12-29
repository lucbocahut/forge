"""How much power a machine has, from what it says every few minutes. Pure, like allocate.py: a state and a sample in, a new state out.

sample    at, battery (0..1, or None: this machine has none), charger_w (0: not connected), used_w (or None),
          speed (a tiny fixed calculation compared with this machine's normal, 1 is normal; or None), theirs (app builds and simulators that Forge did not start)
state     what `follow` returned last, or None. It can be kept as JSON.
view      what the rules in allocate.py want: level, held, one_fits, theirs_until

The system says "charging" while the battery drains, so only the battery over time decides.
A level is entered at once and left only when things are clearly better, so work does not flicker on and off.
"""
LEVELS = ('enough', 'little', 'very little', 'empty')
WINDOW, SURE = 1200, 300         # the battery is compared over up to 20 minutes, and at least 5
LITTLE, VERY_LITTLE, EMPTY = .40, .20, .10
TOP = .90                        # above this a sinking battery is no reason to do less
STALE = 600                      # facts older than this are never good news
ALIVE = 2 * 3600                 # a machine that still runs after this long without facts was not nearly empty
HELD, FREE = .25, .6             # of the normal speed: the system holds the processors back, and no longer
ONE_JOB_W = 25                   # what a laptop uses with one heavy job
THEIRS, PAUSE = 3600, 600        # how long somebody else's app build goes first, and the pause that ends it


def follow(state, sample):
    old = state or {'level': 'enough', 'points': [], 'short_w': 0, 'held': False, 'theirs_since': None, 'theirs_at': None, 'at': None}
    now, battery = sample['at'], sample['battery']
    if old['at'] is not None and now <= old['at']:             # an old message that came late
        return old
    speed, held = sample['speed'], old['held']
    if speed is not None:
        held = speed < HELD or held and speed < FREE
    theirs_at = now if sample['theirs'] else old['theirs_at']
    theirs_since = None if theirs_at is None or now - theirs_at > PAUSE else now if old['theirs_since'] is None else old['theirs_since']
    new = {'at': now, 'battery': battery, 'charger_w': sample['charger_w'], 'used_w': sample['used_w'], 'held': held, 'theirs_since': theirs_since, 'theirs_at': theirs_at,
           'points': [], 'short_w': 0, 'sinks': 0}
    if battery is None:
        return new | {'level': 'little' if held else 'enough'}
    same = abs(sample['charger_w'] - old.get('charger_w', 0)) <= .2 * sample['charger_w']         # what the battery did with another charger says nothing
    points = [p for p in old['points'] if same and now - p[0] <= WINDOW] + [[now, battery]]
    change = battery - points[0][1] if now - points[0][0] >= SURE else 0
    sinks, rises = change <= -.02, change >= .01
    short_w = max(old['short_w'], sample['charger_w']) if sinks else old['short_w']
    level = LEVELS.index(old['level'])
    worse = 3 if battery <= EMPTY and not rises else 2 if battery <= VERY_LITTLE and not rises else 1 if battery <= LITTLE or sinks and battery < TOP or held else 0
    if worse >= level:
        level = worse
    elif level == 3 and rises and battery >= EMPTY + .05:
        level = 2
    elif level == 2 and battery >= VERY_LITTLE + .10:
        level = 1
    elif level == 1 and not sinks and battery >= LITTLE + .10 and (sample['charger_w'] >= 1.25 * short_w or battery >= .95):       # the charger it sank with is still too weak
        level, short_w = 0, 0
    return new | {'level': LEVELS[level], 'points': points, 'short_w': short_w, 'sinks': -change / (now - points[0][0]) if sinks else 0}


def view(state, now):
    """None for a machine that never said anything."""
    if state is None:
        return None
    level, old = state['level'], now - state['at']
    if state['battery'] is not None and (old > ALIVE or old > STALE and level == 'enough'):
        level = 'little'
    return {'level': level, 'held': state['held'] and old <= STALE, 'one_fits': state['battery'] is None or state['battery'] > LITTLE or state['charger_w'] >= ONE_JOB_W,
            'theirs_until': state['theirs_since'] + THEIRS if state['theirs_since'] is not None and old <= STALE else None}


def warning(state):
    """What the owner should know now, or None: {'charger_w', 'used_w', 'empty_at'}. It is said once for each charger."""
    if state is None or state['battery'] is None or not state['sinks'] or state['level'] == 'enough':
        return None
    return {'charger_w': state['charger_w'], 'used_w': state['used_w'], 'empty_at': state['at'] + state['battery'] / state['sinks']}
