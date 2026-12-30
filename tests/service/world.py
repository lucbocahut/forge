"""Forge as one program with an invented GitHub and an invented model. Everything between them is real; with FORGE_BOX_LIVE also the containers.

`python3 -m tests.service.world <plan.json>` runs it as a program of its own, so that a test can kill it."""
import json
import os
from pathlib import Path
import sys
import threading
import time

from forge.box.docker import Docker
from forge.service import briefs, settings
from forge.service.service import Forge
from tests.box.pretend import Pretend
from tests.box.world import KEY

LIVE, FILTER = os.environ.get('FORGE_BOX_LIVE'), os.environ.get('FORGE_BOX_SECCOMP')
REPO = 'someone/thing'
AGENTS = {'manager': 'kind = "manager"\nmodel = "claude"', 'juno': 'kind = "builder"\nmodel = "claude"', 'bolt': 'kind = "builder"\nmodel = "codex"',
          'rune': 'kind = "inspector"\nlooks_at = "code"\nmodel = "codex"', 'iris': 'kind = "inspector"\nlooks_at = "code"\nmodel = "claude"'}


def write_settings(folder, more=''):
    (folder / 'agents').mkdir(parents=True)
    for name, text in AGENTS.items():
        (folder / 'agents' / (name + '.toml')).write_text(f'name = "{name}"\nmemory = 1\n{text}\n')
    (folder / 'forge.toml').write_text(f'''root = "{folder / 'data'}"
[machine]
keep = 1
profile = "forge-box"
[projects."{REPO}"]
people = ["Owner"]
test = "sh test.sh"
memory = 1
{more}''')
    return folder / 'forge.toml'


class Model:
    """What the invented model answers. The plan says what goes wrong, and how often."""

    def __init__(self, plan):
        self.plan, self.folder = plan, Path(plan['folder'])

    def once(self, what):
        """True as often as the plan says, also over a restart. A session asks once: its package is made once."""
        if what not in self.plan.get('trouble', {}):
            return False
        path = self.folder / ('happened-' + what)
        n = int(path.read_text()) if path.exists() else 0
        if n >= self.plan['trouble'][what]:
            return False
        path.write_text(str(n + 1))
        return True

    def answer(self, c, told):
        done = lambda result: {'outcome': 'done', 'summary': 'Done.', 'missing': [], 'why': None, 'result': result}
        facts = told['facts'] if 'facts' in told else told
        if c['task'] == 'manage':
            works, ask = [], []
            for i in facts['issues']:
                if i['title'].startswith('Which') and not facts['asked']:
                    ask.append({'number': i['number'], 'text': 'Which colour?', 'why': 'It is a matter of taste.', 'advice': 0, 'final': False,
                                'options': [{'text': x, 'then': '', 'allows': False} for x in ('Blue', 'Green')]})
                elif i['open'] and not any(i['number'] in w['issues'] for w in facts['work']):
                    works.append({'title': i['title'], 'why': i['text'], 'issues': [i['number']], 'checks': [c for c in facts['checks'] if c in i['title']], 'needs': [], 'wish': self.plan.get('wish', 'juno'), 'urgent': False, 'after': None, 'final': False, 'permit': None})
            named = {n for w in works for n in w['issues']} | {a['number'] for a in ask}
            failed = sorted({e['work'] for e in facts['events'] if e['kind'] == 'failed'})
            return [], done({'works': works, 'ask': ask, 'drop': [], 'go_on': [{'work': w, 'why': '', 'wish': self.plan.get('wish'), 'needs': [], 'lacks': None} for w in failed], 'because': [{'work': w, 'text': 'It was too short.'} for w in failed], 'judged': [{'finding': f['finding'], 'word': 'right'} for f in facts['to_judge']], 'leave_out': [], 'overrule': [], 'nothing': sorted({e['issue'] for e in facts['events'] if e['issue']} - named)})
        if c['task'] == 'build':
            if self.plan.get('waits') and self.once('waits'):
                return ['draft'], {'outcome': 'waits', 'summary': 'The Mac is not free.', 'missing': [], 'why': None, 'result': None}
            return ['.2' if self.once('hasty') else self.plan.get('slow', '.2'), 'commit'], done({'title': 'Add it', 'changes': ['A new file.'], 'how_tested': 'By hand.'})
        earlier = [{'finding': f['finding'], 'repaired': True} for f in facts['to_check']]
        if self.once('refuse'):
            return [], done({'passed': False, 'findings': [{'where': 'new file', 'problem': 'It says too little.', 'happens_when': 'Always.', 'breaks': 'issue'}], 'earlier': earlier, 'advice': [], 'looked_at': ['all of it']})
        return ['phone'] if LIVE and c['about'] == 'simulator' else [], done({'passed': True, 'findings': [], 'earlier': earlier, 'advice': [], 'looked_at': ['all of it']})


class Images:
    offers = {}

    def __init__(self, image):
        self.image = image

    def of(self, agent):
        return self.image

    any = lambda self, program: self.image


class Logins:
    keepers, app = {}, None

    def __init__(self):
        self.doubted = set()

    def login(self, program, until):
        return {'login': {'key': KEY}}

    def github(self, repo):
        return lambda fresh: 'token-one'

    def secrets(self):
        return [KEY]


def make(plan, docker=None):
    folder = Path(plan['folder'])
    forge = Forge(settings.read(folder / 'forge.toml'), Logins(), None, docker=docker or Docker(), images=Images(plan['image']), name=plan['name'], seccomp=plan.get('seccomp'), user='1000:1000',
                  more={} if LIVE else {'boot': lambda: 'boot-1'}, hub_more=dict(address=plan['github'], site=plan['github'], timeout=5))
    model, real = Model(plan), forge.hands.prepare

    def prepare(c):
        given = real(c)
        if given['settings']['program']:
            do, answer = model.answer(c, given['facts'])
            if c['about'] == 'simulator' and (model.once('blind') or not LIVE and not forge.bridge.phones.act(c['fence'], {'act': 'tap', 'x': 3, 'y': 4})):
                do = []                    # it says that it passed the app and never looked
            with open(folder / 'told.jsonl', 'a') as told:
                told.write(json.dumps({'fence': c['fence'], 'task': c['task'], **{k: given[k] for k in ('facts', 'instructions')}}) + '\n')
            given = {**given, 'settings': {**given['settings'], 'program': 'fake', 'network': 'none'}, 'facts': {'do': do, 'answer': answer, 'file': f'new-{c["work"]}.txt', 'text': c['fence'] + '\n'}}
        given['settings']['limits'] = {**given['settings']['limits'], 'disk_mb': 64}
        given['settings'] = {**given['settings'], 'network': 'none'}
        return given
    forge.hands.prepare = prepare
    return forge


def main(path):
    forge = make(json.loads(Path(path).read_text()))
    with forge.alone():
        forge.start()
        print('started', flush=True)
        threading.Event().wait()


if __name__ == '__main__':
    main(sys.argv[1])
