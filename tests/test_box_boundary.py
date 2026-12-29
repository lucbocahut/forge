"""What is asked of the container program, and that nothing weaker or foreign is ever used."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from forge.box.boundary import Boundary, Refused
from forge.box.docker import Unclear
from tests.box.pretend import Pretend

IMAGE = 'sha256:' + 'a' * 64


class BoundaryTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.docker = Pretend(self.root); self.addCleanup(self.docker.close)
        self.place = Boundary(self.docker, name='t', apparmor='private-proc', seccomp='/etc/filter.json', packages='/run/packages')

    def settings(self, **more):
        return {'image': IMAGE, 'program': 'claude', 'network': 'packages', 'code': 'read',
                'limits': {'memory_mb': 4096, 'processor': 2, 'processes': 256, 'disk_mb': 1024, 'minutes': 20}, **more}

    def put(self, fence='f1', given='g', **more):
        self.place.put(fence, self.settings(**more), self.root / 'input', given)

    def made(self, part, fence='f1'):
        return next(a for a in self.docker.calls if a[0] == 'create' and self.place.base(fence) + part in a)

    def box(self, part, fence='f1'):
        return self.docker.things['container'][self.place.base(fence) + part]

    def test_every_container_is_locked_the_same_way(self):
        self.put()
        for part in ('-agent', '-gateway', '-keeper'):
            asked = ' '.join(self.made(part))
            for want in ('--read-only', '--cap-drop ALL', '--security-opt no-new-privileges', '--user 1000:1000', '--pids-limit', '--memory', '--memory-swap', '--cpus', '--ipc private',
                         'net.ipv4.ip_forward=0', '--pull=never', 'max-size=1m'):
                self.assertIn(want, asked, part)
            for never in ('--privileged', '--cap-add', '--device', '--publish', '-p ', '--pid ', '--volumes-from', '--network host', 'docker.sock', '--restart'):
                self.assertNotIn(never, asked, part)
        asked = ' '.join(self.made('-agent'))
        for want in ('apparmor=private-proc', 'seccomp=/etc/filter.json', '--dns 127.0.0.1', '--init', '/tmp:rw,nosuid,nodev,size=256m'):
            self.assertIn(want, asked)

    def test_the_agent_gets_its_work_folder_and_a_read_only_package_and_nothing_else(self):
        self.put()
        base = self.place.base('f1')
        self.assertEqual({(m['Source'], m['Destination'], m['RW']) for m in self.box('-agent')['Mounts']},
                         {(base + '-work', '/work', True), (str(self.root / 'input'), '/run/forge-input', False)})
        self.assertEqual([(m['Source'], m['RW']) for m in self.box('-gateway')['Mounts']], [('/run/packages', False)])
        self.assertEqual([(m['Source'], m['RW']) for m in self.box('-keeper')['Mounts']], [(base + '-work', False)])

    def test_only_the_gateway_has_a_way_out(self):
        self.put()
        net = self.place.base('f1') + '-net'
        self.assertEqual({p: set(self.box(p)['NetworkSettings']['Networks']) for p in ('-agent', '-keeper', '-gateway')},
                         {'-agent': {net}, '-keeper': {net}, '-gateway': {net, 't-uplink'}})
        self.assertTrue(self.docker.things['network'][net]['Internal'])

    def test_no_packages_and_no_model_mean_no_way_out_at_all(self):
        self.put('f1', network='none')
        self.assertIn('--no-registry', self.made('-gateway'))
        self.assertNotIn('forge-registry', self.made('-gateway'))
        self.put('f2', network='none', program=None)
        self.assertFalse([n for n in self.docker.things['container'] if n.startswith(self.place.base('f2')) and n.endswith('-gateway')])
        self.assertNotIn('HTTPS_PROXY', Boundary.environment(self.settings(network='none', program=None)))

    def test_all_three_containers_together_stay_within_the_one_number(self):
        self.put()
        self.assertEqual(sum(self.box(p)['HostConfig']['Memory'] for p in ('-agent', '-gateway', '-keeper')), 4096 * 1024**2)

    def test_the_login_is_in_no_command(self):
        self.put(); self.place.hand('f1', {'login': {'key': 'invented-login-key'}})
        self.assertNotIn('invented-login-key', str(self.docker.calls))

    def test_a_second_time_makes_nothing_new(self):
        self.put(); before = len([c for c in self.docker.calls if 'create' in c])
        self.put()
        self.assertEqual(len([c for c in self.docker.calls if 'create' in c]), before)

    def test_sessions_share_nothing(self):
        self.put('f1'); self.put('f2')
        self.assertTrue(self.place.remove('f1'))
        self.assertEqual(self.place.look(), {'f2': 'ready'})
        self.assertFalse(set(self.docker.things['volume']) & {self.place.base('f1') + '-work'})

    def test_anything_changed_is_refused(self):
        self.put(); good = deepcopy(self.docker.things); base = self.place.base('f1')
        def change(kind, name, *path):
            *path, last, value = path
            self.docker.things = deepcopy(good)
            at = self.docker.things[kind][base + name]
            for p in path:
                at = at[p]
            at[last] = value
        for args in (('network', '-net', 'Internal', False), ('network', '-net', 'Options', {}), ('volume', '-work', 'Options', 'o', 'size=1g'),
                     ('container', '-agent', 'HostConfig', 'Privileged', True), ('container', '-agent', 'HostConfig', 'CapAdd', ['SYS_ADMIN']), ('container', '-agent', 'HostConfig', 'CapDrop', []),
                     ('container', '-agent', 'HostConfig', 'ReadonlyRootfs', False), ('container', '-agent', 'HostConfig', 'Memory', 0), ('container', '-agent', 'HostConfig', 'PidMode', 'host'),
                     ('container', '-agent', 'HostConfig', 'SecurityOpt', ['no-new-privileges']), ('container', '-agent', 'Config', 'User', '0'), ('container', '-agent', 'Config', 'Image', 'x'),
                     ('container', '-gateway', 'HostConfig', 'PortBindings', {'80/tcp': []}), ('container', '-keeper', 'Mounts', 0, 'RW', True),
                     ('container', '-keeper', 'NetworkSettings', 'Networks', 'bridge', {}), ('container', '-agent', 'NetworkSettings', 'Networks', 't-uplink', {})):
            change(*args)
            with self.subTest(args), self.assertRaises(Refused):
                self.put()

    def test_another_package_or_another_owner_is_refused(self):
        self.put()
        with self.assertRaises(Refused):
            self.put(given='other')
        self.docker.things['volume'][self.place.base('f1') + '-work']['Labels']['forge.fence'] = 'f2'
        before = deepcopy(self.docker.things)
        with self.assertRaises(Refused):
            self.place.remove('f1')
        self.assertEqual(self.docker.things, before)

    def test_what_was_started_is_not_put_again(self):
        self.put(); self.box('-agent')['State'] = {'Status': 'exited', 'Running': False}
        with self.assertRaises(Unclear):
            self.put()

    def test_an_image_without_an_exact_number_and_loose_limits_are_refused(self):
        limits = self.settings()['limits']
        for more in ({'image': 'agent:latest'}, {'network': 'open'}, {'code': 'all'}, *({'limits': {**limits, k: v}} for k, v in (('memory_mb', 300), ('disk_mb', 4096), ('processes', 0), ('processor', 0)))):
            with self.subTest(more), self.assertRaises(Refused):
                self.put('f3', **more)
        self.assertEqual(self.place.look(), {})
        with self.assertRaises(Refused):
            Boundary(self.docker, name='t').put('f3', self.settings(), self.root, 'g')

    def test_an_old_container_program_is_refused_before_anything_is_made(self):
        real = self.docker.answer
        self.docker.answer = lambda args, input: b'27.5.1' if args[0] == 'version' else real(args, input)
        with self.assertRaisesRegex(Refused, 'Docker 28'):
            self.put()
        self.assertEqual(self.place.look(), {})


if __name__ == '__main__':
    unittest.main()
