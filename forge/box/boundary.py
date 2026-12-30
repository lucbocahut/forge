"""Where a session runs: a package goes in, a package comes out, and nothing else crosses.

`look`, `put`, `hand`, `start`, `beat`, `ask`, `ended`, `take`, `ready` and `remove` are all the runner knows about it. Here it is a locked room in
the container program of this machine: its own network without a way out, a bounded work folder, two small helpers, and the agent's container.

Every name follows from the session's fence, so a second start finds what the first one made. Whatever is found is compared
with what was asked; anything else is refused, never used.
"""
import hashlib
import io
import json
import re
import tarfile
import time

from .docker import Unclear

MB = 1024**2
MAX_REPORT, MAX_CHANGES, MAX_TALK, MAX_READY = 256 * 1024, 16 * MB, 64 * MB, 4096 * MB
KEEPER_MB, GATEWAY_MB = 48, 208                    # the helpers' share of the memory a session gets
PYTHON = '/usr/local/bin/python3'
ISOLATED = 'com.docker.network.bridge.gateway_mode_ipv4'
WAIT = 'import signal; signal.signal(signal.SIGTERM, lambda *_: exit()); signal.pause()'
PARTS = (('container', '-agent'), ('container', '-gateway'), ('container', '-keeper'), ('volume', '-work'), ('network', '-net'))
ID = re.compile(r'(?:[^\s@]+@)?sha256:[0-9a-f]{64}')

OWN = ('PATH', 'HOME', 'LANG')                              # these the program inside sets itself
SECRET = re.compile('KEY|TOKEN|SECRET|PASS|AUTH|CREDENTIAL|LOGIN', re.I)


class Refused(RuntimeError):
    """This can never become right by trying again."""


class Boundary:
    def __init__(self, docker, *, name='forge', apparmor=None, seccomp=None, user='1000:1000', packages=None):
        """`packages`: the folder with the socket of the host's package cache. Without it the gateway asks the public registries."""
        self.docker, self.name, self.apparmor, self.seccomp, self.user, self.packages = docker, name, apparmor, seccomp, user, packages
        self.uplink, self.said = name + '-uplink', {}

    def base(self, fence):
        return f'{self.name}-{hashlib.sha256(fence.encode()).hexdigest()[:24]}'

    # ---- looking

    def look(self):
        """{fence: 'partly', 'ready', 'running' or 'ended'} for everything here that carries this Forge's name. Raises when unclear."""
        found = {}
        for kind in ('container', 'volume', 'network'):
            field = '{{.Names}}\t{{.State}}' if kind == 'container' else '{{.Name}}\t'
            raw = self.docker([kind, 'ls', *(['-a'] if kind == 'container' else []), '--filter', f'label=forge.box={self.name}',
                               '--format', '{{.Label "forge.fence"}}\t' + field])
            for line in raw.decode().splitlines():
                fence, name, state = line.split('\t')
                found.setdefault(fence, 'partly')
                if name.endswith('-agent'):
                    found[fence] = {'created': 'ready', 'exited': 'ended', 'dead': 'ended'}.get(state, 'running')
        return found

    def inspect(self, kind, name):
        """None only when the list of all of them does not have it."""
        field = '{{.Names}}' if kind == 'container' else '{{.Name}}'
        names = self.docker([kind, 'ls', *(['-a'] if kind == 'container' else []), '--format', field]).decode().splitlines()
        if name not in names:
            return None
        value = json.loads(self.docker([kind, 'inspect', name]))
        if len(value) != 1:
            raise Unclear('more than one of ' + name)
        return value[0]

    # ---- making

    def labels(self, fence, given):
        return {'forge.box': self.name, 'forge.fence': fence, 'forge.given': given}

    def closed(self, program):
        """The filters every agent runs under."""
        out = []
        if self.apparmor:
            out += ['--security-opt', 'apparmor=' + self.apparmor, '--security-opt', 'systempaths=unconfined']
        elif program:
            raise Refused("a model program needs the host's AppArmor profile, or its own sandbox does not work")
        return out + (['--security-opt', f'seccomp={self.seccomp}'] if self.seccomp else [])

    def gateway(self, base, net, labels, image, program, packages, phone=None):
        self.outside()
        command = ['-I', '/opt/forge/gateway.py', *(['--provider', program] if program else []), *([] if packages else ['--no-registry']),
                   *(['--registry-socket', '/packages/registry.sock'] if packages and self.packages else []), *(['--phone-socket', '/phone/s'] if phone else [])]
        self.helper(base + '-gateway', networks=[net, self.uplink], labels=labels, image=image, command=command, memory_mb=GATEWAY_MB, processes=64,
                    mounts=[*([('bind', str(self.packages), '/packages', False)] if packages and self.packages else []), *([('bind', str(phone), '/phone', False)] if phone else [])],
                    aliases=['forge-egress', *(['forge-registry'] if packages else [])])

    def answers(self, base):
        for _ in range(50):
            if b'ready' in self.docker(['logs', '--tail', '1', base + '-gateway']):
                return
            time.sleep(.1)
        raise Unclear('the gateway does not answer')

    @staticmethod
    def same(value, labels, kind):
        actual = (value.get('Config', {}) if kind == 'container' else value).get('Labels') or {}
        if any(actual.get(k) != v for k, v in labels.items()):
            raise Refused('something else has the name of this session')

    def make(self, kind, name, labels, args):
        value = self.inspect(kind, name)
        if value is None:
            marks = [x for k, v in labels.items() for x in ('--label', f'{k}={v}')]
            self.docker(['create', '--pull=never', '--name', name, *marks, *args] if kind == 'container' else [kind, 'create', *marks, *args, name])
            value = self.inspect(kind, name)
            if value is None:
                raise Unclear(name + ' was not made')
        self.same(value, labels, kind)
        return value

    def network(self, name, labels):
        value = self.make('network', name, labels, ['--driver', 'bridge', '--internal', '--opt', ISOLATED + '=isolated'])
        if value.get('Internal') is not True or value.get('EnableIPv6') or value.get('Driver') != 'bridge' or value.get('Options', {}).get(ISOLATED) != 'isolated':
            raise Refused('the network is not closed')

    def outside(self):
        """The helpers' way out. Helpers of different sessions cannot reach each other on it."""
        closed = 'com.docker.network.bridge.enable_icc'
        value = self.make('network', self.uplink, {'forge.uplink': self.name}, ['--driver', 'bridge', '--opt', closed + '=false'])
        if value.get('Options', {}).get(closed) != 'false':
            raise Refused('the way out joins sessions')

    def volume(self, name, labels, disk_mb):
        options = {'type': 'tmpfs', 'device': 'tmpfs', 'o': f'size={disk_mb * MB},uid=1000,gid=1000,mode=0700,nosuid,nodev'}
        value = self.make('volume', name, labels, ['--driver', 'local', *[x for k, v in options.items() for x in ('--opt', f'{k}={v}')]])
        if value.get('Driver') != 'local' or value.get('Options') != options:
            raise Refused('the work folder has another size')

    def container(self, name, labels, *, image, command, networks, mounts, memory_mb, processes, processor, user, extra=(), aliases=(), init=False):
        """One locked container, not started. Mounts are (kind, source, target, writable)."""
        value = self.make('container', name, labels, [
            '--read-only', '--user', user, '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--ipc', 'private', *(['--init'] if init else []),
            '--pids-limit', str(processes), '--memory', f'{memory_mb}m', '--memory-swap', f'{memory_mb}m', '--cpus', str(processor),
            '--log-driver', 'json-file', '--log-opt', 'max-size=1m', '--log-opt', 'max-file=1', '--sysctl', 'net.ipv4.ip_forward=0',
            '--network', networks[0], *[x for a in aliases for x in ('--network-alias', a)],
            *[x for kind, source, target, writable in mounts for x in ('--mount', f'type={kind},source={source},target={target}'
                                                                       + ('' if writable else ',readonly') + (',volume-nocopy' if kind == 'volume' else ''))],
            *extra, '--entrypoint', PYTHON, image, *command])
        config, host = value['Config'], value['HostConfig']
        there = {(m['Type'], m['Name'] if m['Type'] == 'volume' else m['Source'], m['Destination'], m['RW']) for m in value.get('Mounts', [])}
        joined = set(value.get('NetworkSettings', {}).get('Networks', {}))
        security = host.get('SecurityOpt') or []
        wrong = [what for what, bad in {
            'program': config.get('Image') != image or config.get('Entrypoint') != [PYTHON] or config.get('Cmd') != list(command),
            'user': config.get('User') != user,
            'rights': host.get('Privileged') or host.get('CapAdd') or 'ALL' not in (host.get('CapDrop') or [])
                      or not {'no-new-privileges', 'no-new-privileges:true'} & set(security),
            'system files': host.get('ReadonlyRootfs') is not True,
            'limits': (host.get('Memory'), host.get('MemorySwap'), host.get('PidsLimit'), host.get('NanoCpus'))
                      != (memory_mb * MB, memory_mb * MB, processes, round(processor * 1e9)),
            'host': host.get('PortBindings') or host.get('Devices') or host.get('PidMode') or host.get('UTSMode') or host.get('IpcMode') != 'private'
                    or host.get('NetworkMode') != networks[0],
            'folders': there != set(mounts),
            'network': networks[0] not in joined or joined - set(networks),
            'filters': any(x not in security for flag, x in zip(extra, extra[1:]) if flag == '--security-opt' and x.startswith('apparmor=')),
        }.items() if bad]
        if wrong:
            raise Refused(f'{name} is not what was asked: ' + ', '.join(wrong))
        return value

    def helper(self, name, *, networks, **spec):
        value = self.container(name, networks=networks, processor=1, user=self.user, **spec)
        for network in networks[1:]:
            if network not in value['NetworkSettings']['Networks']:
                self.docker(['network', 'connect', network, name])
        if value['State']['Status'] in ('created', 'exited'):
            self.docker(['start', name])
        value = self.inspect('container', name)
        if not value or value['State'].get('Running') is not True:
            raise Unclear(name + ' does not run')

    def qualify(self):
        version = self.docker(['version', '--format', '{{.Server.Version}}']).decode()
        found = re.match(r'(\d+)\.', version)
        if not found or int(found[1]) < 28:
            raise Refused('closed networks need Docker 28 or newer')

    def put(self, fence, settings, folder, given):
        """The package in: everything of one session, up to its container, which is made but not started."""
        image, limits, program = settings['image'], settings['limits'], settings.get('program')
        memory = limits['memory_mb'] - KEEPER_MB - GATEWAY_MB       # one number counts for all three, as the engine does
        if not ID.fullmatch(image) or memory < 256 or not 32 <= limits['disk_mb'] < memory or not 16 <= limits['processes'] <= 4096 or not 0 < limits['processor'] <= 64:
            raise Refused('the image or the limits are not usable')
        if settings['network'] not in ('packages', 'none') or settings['code'] not in ('write', 'read', 'none'):
            raise Refused('unknown network or code access')
        phone = settings.get('phone') or settings.get('mac')   # the folder with this session's door to an iPhone (forge/mac/phones.py) or a Mac (workshops.py)
        if phone and (not program or ',' in str(phone)):
            raise Refused('only a model program gets a phone or a Mac')
        if ',' in str(folder) or (self.packages and ',' in str(self.packages)):
            raise Refused('a folder name with a comma')
        self.qualify()
        base, labels = self.base(fence), self.labels(fence, given)
        net, work = base + '-net', base + '-work'
        self.network(net, labels)
        self.volume(work, labels, limits['disk_mb'])
        # The work folder lives in memory and is lost when nobody holds it. The keeper holds it until its content is saved.
        self.helper(base + '-keeper', networks=[net], labels=labels, image=image, command=['-I', '-c', WAIT], mounts=[('volume', work, '/kept', False)],
                    memory_mb=KEEPER_MB, processes=16)
        packages = settings['network'] == 'packages'
        if program or packages:
            self.gateway(base, net, labels, image, program, packages, phone)
        extra = ['--dns', '127.0.0.1', '--tmpfs', '/tmp:rw,nosuid,nodev,size=256m', '--workdir', '/work', '--env', 'HOME=/work/home', *self.closed(program)]
        made = self.container(base + '-agent', labels, image=image, command=['-I', '/opt/forge/job.py'], networks=[net], init=True, user='1000:1000',
                              mounts=[('volume', work, '/work', True), ('bind', str(folder), '/run/forge-input', False)], memory_mb=memory,
                              processes=limits['processes'], processor=limits['processor'], extra=extra)
        if made['State']['Status'] != 'created':
            raise Unclear('it was started before')
        if program or packages:                                # it starts while the rest is made
            self.answers(base)

    @staticmethod
    def environment(settings):
        """Public addresses only. The agent's container has no other way out than these two names."""
        skip = 'forge-registry,127.0.0.1,localhost'
        out = {k: 'http://forge-egress:3128' for k in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy')} if settings.get('program') else {}
        if settings['network'] == 'packages':
            out.update(npm_config_registry='http://forge-registry:8081/registry.npmjs.org/', PIP_INDEX_URL='http://forge-registry:8081/pypi.org/simple/',
                       PIP_TRUSTED_HOST='forge-registry')
        return {**out, 'NO_PROXY': skip, 'no_proxy': skip}

    def declared(self, image):
        """What the image itself says about its tools, such as where a package manager lies. Images hold no secret; a name that sounds like one stays behind all the same."""
        if image not in self.said:
            said = json.loads(self.docker(['image', 'inspect', '--format', '{{json .Config.Env}}', image])) or []
            self.said[image] = {k: v for k, _, v in (x.partition('=') for x in said) if k not in OWN and not k.startswith(('GIT_', 'LD_')) and not SECRET.search(k)}
        return self.said[image]

    # ---- running

    def agent(self, fence):
        return self.base(fence) + '-agent'

    def hand(self, fence, login):
        """The login, after everything else and straight into the work folder: never in an image, a command or a setting."""
        raw, out = json.dumps(login).encode(), io.BytesIO()
        with tarfile.open(fileobj=out, mode='w') as pack:
            info = tarfile.TarInfo('login.json')
            info.size, info.mode, info.uid, info.gid = len(raw), 0o600, 1000, 1000
            pack.addfile(info, io.BytesIO(raw))
        self.docker(['cp', '-a', '-', self.agent(fence) + ':/work/'], input=out.getvalue())

    def start(self, fence):
        self.docker(['start', self.agent(fence)], timeout=60)

    def ask(self, fence, force=False):
        """To stop. With force nobody is asked."""
        self.docker(['kill', *([] if force else ['--signal', 'TERM']), self.agent(fence)], check=False)

    def beat(self, fence):
        """Its last sign of life: when, how much it said, and what it used."""
        last = {}
        for line in self.docker(['logs', '--tail', '3', self.agent(fence)]).splitlines():
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict) and 'alive' in value:
                last = {k: v for k, v in value.items() if type(v) in (int, float)}
        return last

    def ended(self, since, seconds):
        """Waits until an agent's container ends, or ended since then. False when none did in this time."""
        lines = self.docker.lines(['events', '--since', f'{since:.6f}', '--filter', 'event=die', '--filter', f'label=forge.box={self.name}',
                                   '--format', '{{.Actor.Attributes.name}}'], seconds)
        try:
            return any(line.endswith(b'-agent') for line in lines)
        finally:
            lines.close()

    def ready(self, fence, folder, target):
        """The installed packages of a session, as one file that nobody here unpacks."""
        return self.docker.save(['cp', f'{self.agent(fence)}:/work/repository/{folder}', '-'], target, MAX_READY, 600)

    def take(self, fence, changes):
        """The package out, unread: {'code', 'memory', 'report', 'changes', 'conversation'}. What is missing or too big is None."""
        value = self.inspect('container', self.agent(fence))
        if value is None or value['State'].get('Running'):
            raise Unclear('it has not ended')
        return {'code': value['State']['ExitCode'], 'memory': bool(value['State'].get('OOMKilled')), 'report': self.file(fence, 'outcome.json', MAX_REPORT),
                'changes': self.file(fence, 'output.bundle', MAX_CHANGES) if changes else None, 'conversation': self.file(fence, 'conversation', MAX_TALK)}

    def file(self, fence, name, limit):
        """One plain file. A link or a folder in its place is not one."""
        raw = self.docker(['cp', f'{self.agent(fence)}:/work/home/{name}', '-'], limit=limit + 65536, timeout=120, check=False)
        try:
            with tarfile.open(fileobj=io.BytesIO(raw or b'')) as pack:
                files = pack.getmembers()
                return pack.extractfile(files[0]).read() if len(files) == 1 and files[0].isfile() and files[0].size <= limit else None
        except tarfile.TarError:
            return None

    # ---- one short job of Forge itself, as closed off as an agent and without any code of a project

    def errand(self, name, image=None, script=None, *, program=None, folder=None, inside=None, user=None, memory_mb=1024, seconds=100):
        """Runs `script` with the image's own Python -> (exit code, what it said). `program`: whose service it may reach; without it, nothing.
        `folder` is the one thing it can change that stays, seen as `inside`. One that a crash left behind is first let to its end;
        without a script that is all."""
        fence = 'errand:' + name
        base, labels, agent = self.base(fence), self.labels(fence, name), self.agent(fence)
        left = self.inspect('container', agent)
        if left and left['State'].get('Running'):
            self.docker(['wait', agent], timeout=seconds, check=False)
        if not self.remove(fence):
            raise Unclear('something of it is still there')
        if script is None:
            return None
        self.qualify()
        user = user or self.user                               # a folder of this host needs the user it belongs to
        number, group = user.split(':')
        try:
            self.network(base + '-net', labels)
            if program:
                self.gateway(base, base + '-net', labels, image, program, False)
                self.answers(base)
            way = self.environment({'program': program, 'network': 'none'})
            extra = ['--dns', '127.0.0.1', '--tmpfs', '/tmp:rw,nosuid,nodev,size=64m', '--tmpfs', f'/work:rw,nosuid,nodev,size=64m,mode=0700,uid={number},gid={group}',
                     '--workdir', '/work', '--env', 'HOME=/work/home', *[x for k, v in way.items() for x in ('--env', f'{k}={v}')], *self.closed(True)]
            self.container(agent, labels, image=image, command=['-I', '-c', script], networks=[base + '-net'], init=True, user=user,
                           mounts=[('bind', str(folder), inside, True)] if folder else [], memory_mb=memory_mb, processes=256, processor=1, extra=extra)
            self.docker(['start', agent], timeout=60)
            ended = self.docker(['wait', agent], timeout=seconds, check=False)
            said = self.docker(['logs', '--tail', '40', agent], check=False) or b''
            return int(ended) if ended and ended.strip().isdigit() else None, said.decode(errors='replace')
        finally:
            self.remove(fence)

    # ---- removing

    def remove(self, fence):
        """Looks at everything first, so that nothing with another owner is touched. True only when all of it is proven gone."""
        there = []
        for kind, part in PARTS:
            value = self.inspect(kind, self.base(fence) + part)
            if value is not None:
                self.same(value, {'forge.box': self.name, 'forge.fence': fence}, kind)
                there.append((kind, self.base(fence) + part))
        for kind, name in there:
            self.docker([kind, 'rm', *(['--force'] if kind == 'container' else []), name], check=False, timeout=60)
        return all(self.inspect(kind, self.base(fence) + part) is None for kind, part in PARTS)
