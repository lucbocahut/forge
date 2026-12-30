"""How much power a machine has, from what it says every few minutes. Pure, like allocate.py: a state and a sample in, a new state out.

sample    at, battery (0..1, or None: this machine has none), charger_w (0: not connected; None: not known), used_w (or None),
          speed (a tiny fixed calculation compared with this machine's normal, 1 is normal; or None), theirs (app builds and simulators that Forge did not start),
          free_gb (memory; may be missing or None: an older reader does not say it)
state     what `follow` returned last, or None. It can be kept as JSON.
view      what the rules in allocate.py want: level, held, theirs_until

The system says "charging" while the battery drains, so only the battery over time decides.
A level is entered at once and left only when things are clearly better, so work does not flicker on and off.
A battery that sinks is not yet a reason to do less, only to tell the owner: in the simulator, holding back earlier saved nothing and cost work.
"""
LEVELS = ('enough', 'little', 'very little', 'empty')
WINDOW, SURE = 1200, 300         # the battery is compared over up to 20 minutes, and at least 5
LITTLE, VERY_LITTLE, EMPTY = .30, .20, .10
CLEARLY = {1: .50, 2: .30, 3: .15}      # the battery from which the next better level counts again
SOON = 6 * 3600                  # the owner is told when the battery will be empty within this time
STALE = 600                      # facts older than this are never good news
ALIVE = 2 * 3600                 # a machine that still runs after this long without facts was not nearly empty
HELD, FREE = .25, .6             # of the normal speed: the system holds the processors back, and no longer
THEIRS, PAUSE = 3600, 600        # how long somebody else's app build goes first when something is short, and the pause that ends it
ROOM = 24                        # GB free for one more simulator beside somebody else's: it takes 9 to 14, and 10 stay for what the others may still take


def follow(state, sample):
    old = state or {'level': 'enough', 'points': [], 'held': False, 'theirs_since': None, 'theirs_at': None, 'at': None}
    now, battery = sample['at'], sample['battery']
    if old['at'] is not None and now <= old['at']:             # an old message that came late
        return old
    speed, held = sample['speed'], old['held']
    if speed is not None:
        held = speed < HELD or held and speed < FREE
    theirs_at = now if sample['theirs'] else old['theirs_at']
    theirs_since = None if theirs_at is None or now - theirs_at > PAUSE else now if old['theirs_since'] is None else old['theirs_since']
    new = {'at': now, 'battery': battery, 'charger_w': sample['charger_w'], 'used_w': sample['used_w'], 'held': held, 'held_at': now if held else old.get('held_at'), 'theirs_since': theirs_since, 'theirs_at': theirs_at, 'free_gb': sample.get('free_gb'),
           'points': [], 'sinks': 0}
    if battery is None:
        return new | {'level': 'little' if held else 'enough'}
    gives, gave = sample['charger_w'], old.get('charger_w', 0)
    same = gives == gave or None not in (gives, gave) and abs(gives - gave) <= .2 * gives         # what the battery did with another charger says nothing
    points = [p for p in old['points'] if same and now - p[0] <= WINDOW] + [[now, battery]]
    change = battery - points[0][1] if now - points[0][0] >= SURE else 0
    rises = change >= .01
    level = LEVELS.index(old['level'])
    worse = 3 if battery <= EMPTY and not rises else 2 if battery <= VERY_LITTLE and not rises else 1 if battery <= LITTLE or held else 0
    if worse >= level:
        level = worse
    elif battery >= CLEARLY[level]:
        level -= 1
    return new | {'level': LEVELS[level], 'points': points, 'sinks': -change / (now - points[0][0]) if change <= -.02 else 0}


def short(free_gb, battery, held):
    """Whether there is too little for an app build beside somebody else's. What nobody knows counts as too little."""
    return held or battery is not None and battery <= LITTLE or free_gb is None or free_gb < ROOM


def view(state, now):
    """None for a machine that never said anything."""
    if state is None:
        return None
    level, old = state['level'], now - state['at']
    if state['battery'] is not None and (old > ALIVE or old > STALE and level == 'enough'):
        level = 'little'
    waits = state['theirs_since'] is not None and old <= STALE and (level != 'enough' or short(state.get('free_gb'), state['battery'], state['held']))
    return {'level': level, 'held': state['held'] and old <= STALE, 'theirs_until': state['theirs_since'] + THEIRS if waits else None}


def waits(state, now):
    """Why less begins than usual and when that ends, in a few words, or None. An empty battery ends like one that is very little: then new work begins."""
    has = view(state, now)
    if has is None or has['level'] == 'enough':
        return None
    battery = '' if state['battery'] is None else f'battery {state["battery"]:.0%}'
    if has['level'] != 'little':
        return f'waits: {battery}, goes on at {CLEARLY[2]:.0%}'
    why = 'the processors are held back' if has['held'] else 'nothing was heard about the battery lately' if state['level'] != 'little' else f'{battery}, until {CLEARLY[1]:.0%}'
    return f'one heavy job at a time: {why}'


def held_since(state, since):
    """Whether the processors were held back at some moment after `since`: what failed then says nothing about the work."""
    return state is not None and state.get('held_at') is not None and state['held_at'] >= since


def warning(state):
    """What the owner should know now, or None: {'charger_w', 'used_w', 'empty_at'}. It is said once for each charger."""
    if state is None or state['battery'] is None or not state['sinks'] or state['battery'] / state['sinks'] > SOON:
        return None
    return {'charger_w': state['charger_w'], 'used_w': state['used_w'], 'empty_at': state['at'] + state['battery'] / state['sinks']}
