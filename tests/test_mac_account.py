"""The script for the second account on the Mac, with stand-ins for every command that reads or changes the Mac. Nothing here has rights."""
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
from tempfile import mkdtemp
import unittest

HERE = Path(__file__).parents[1] / 'forge/mac/account'
FAKE = r'''
source "$HERE/account.sh"
set -euo pipefail
sudo() { echo "$*" >> "$LOG"; if [ "$1" = install ]; then cp "${@: -2:1}" "$MADE/$(basename "${@: -1}")" 2>/dev/null || true; fi; }
dscl() { case "$2" in
  -list) echo "someone 501"; echo "runner 550"; [ ! -e "$MADE/account" ] || echo "forgecode 551"; [ -z "${TAKEN:-}" ] || echo "other 551";;
  -read) [ "$4" != GeneratedUID ] || echo "GeneratedUID: ${FOUND:-x}"; [ "$4" != UniqueID ] || echo "UniqueID: 551";; esac; }
exists() { case "$1" in */runner) return 0 ;; */forgecode) [ -e "$MADE/account" ] ;; *) return 1 ;; esac; }
grep() { case "$*" in *pf.conf*) return 0 ;; esac; command grep "$@"; }
id() { case "$*" in -un) echo someone ;; *) echo 501 ;; esac; }
pfctl() { :; }; visudo() { :; }; plutil() { :; }; launchctl() { :; }; uuidgen() { echo GUID; }
pgrep() { [ -n "${BUILDS:-}" ]; }
look() { echo looked >> "$LOG"; false; echo "went on after an error" >> "$LOG"; }
[ -z "${GOOD:-}" ] || look() { echo looked >> "$LOG"; }
if [ -n "${SETTINGS:-}" ]; then eval "$SETTINGS"; fi
main "$@"
'''


@unittest.skipUnless(shutil.which('bash'), 'bash')
class Account(unittest.TestCase):
    def setUp(self):
        self.root = Path(mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.log = self.root / 'log'

    def run_it(self, *argv, **env):
        self.log.write_text('')
        done = subprocess.run(['bash', '-c', FAKE, 'account', *argv], env={'PATH': os.environ['PATH'], 'HOME': str(self.root), 'HERE': str(HERE), 'LOG': str(self.log), 'MADE': str(self.root), **env},
                              capture_output=True, text=True, timeout=60)
        return done.returncode, done.stdout + done.stderr, self.log.read_text().splitlines()

    def test_the_plan_changes_nothing_and_leaves_nothing_out(self):
        code, plan, did = self.run_it('setup', '--runner', 'runner')
        self.assertEqual((code, did), (0, []), plan)
        code, _, did = self.run_it('setup', '--runner', 'runner', '--apply', GOOD='1')
        self.assertEqual(code, 0)
        self.assertIn('looked', did)
        shown = set(re.findall(r'^  sudo (.*)$', plan, re.M)) | set(re.findall(r'^  write (\S+),', plan, re.M))
        for line in did:
            if line in ('-v', 'looked') or 'check' in line:      # the password, and the check, which only looks and tidies up after itself
                continue
            self.assertIn(line.split()[-1] if line.startswith('install') else line, shown)

    def test_what_is_installed(self):
        self.run_it('setup', '--runner', 'runner', '--apply', GOOD='1')
        self.assertEqual([x for x in (self.root / 'forge-code').read_text().splitlines() if not x.startswith('#')], ['runner ALL=(forgecode) NOPASSWD: /Library/ForgeCode/run'])
        program = (self.root / 'run').read_text()
        self.assertNotIn('@', program.replace('"$@"', '').replace('$@', ''))
        rules = [x for x in (self.root / 'firewall.rules').read_text().splitlines() if not x.startswith('#')]
        self.assertTrue(rules and all(x.startswith('block return out quick') and x.endswith('user = 551') for x in rules))    # nobody else is touched
        done = subprocess.run(['bash', str(self.root / 'run'), 'end'], capture_output=True, text=True, timeout=20)
        self.assertEqual((done.returncode, 'only for the code account' in done.stderr), (97, True))                              # in any other account it does nothing

    def test_a_failed_check_takes_the_permission_back(self):
        code, said, did = self.run_it('setup', '--runner', 'runner', '--apply')
        self.assertNotEqual(code, 0)
        self.assertNotIn('went on after an error', did)
        self.assertEqual(did[-1], 'rm /etc/sudoers.d/forge-code')
        self.assertIn('permission was taken back', said)
        code, _, did = self.run_it('check', '--runner', 'runner')
        self.assertEqual((code, 'went on after an error' in did), (1, False))
        self.assertEqual(self.run_it('check', '--runner', 'runner', GOOD='1')[0], 0)

    def test_it_stops_before_it_changes_anything(self):
        for why, env in (('belongs to other', {'TAKEN': '1'}), ('a build is running', {'BUILDS': '1'}), ('are not valid', {'SETTINGS': 'pfctl() { return 1; }'})):
            with self.subTest(why):
                code, said, did = self.run_it('setup', '--runner', 'runner', '--apply', **env)
                self.assertEqual((code, set(did) <= {'-v'}), (1, True), did)
                self.assertIn(why, said)
        for bad in ('root', 'someone', 'no-one', 'a b', 'ALL=(ALL)', ''):
            with self.subTest(bad):
                self.assertEqual(self.run_it('setup', '--runner', bad, '--apply')[::2], (1, []))

    def test_undo_removes_only_what_setup_made(self):
        base = self.root / 'base'
        base.mkdir()
        (base / 'manifest').write_text('user GUID\ngroup GUID\n'), (self.root / 'account').touch()
        here = f'BASE={base}; stat() {{ echo "0 Directory"; }}'
        code, said, did = self.run_it('undo', '--runner', 'runner', '--apply', SETTINGS=here, FOUND='somebody-else')
        self.assertEqual((code, did), (1, ['-v']), said)
        code, said, did = self.run_it('undo', '--runner', 'runner', '--apply', SETTINGS=here, FOUND='GUID')
        self.assertEqual(code, 0, said)
        self.assertEqual(did, ['-v', 'dscl . -delete /Users/forgecode', 'dscl . -delete /Groups/forgecode', f'rm -rf {base}'])

    def test_the_service_files_say_what_is_meant(self):
        def read(what):
            text = subprocess.run(['bash', '-c', f'source "{HERE}/account.sh"; runner=runner; {what}'], capture_output=True, check=True).stdout
            return plistlib.loads(text)
        self.assertEqual(read('firewall')['ProgramArguments'], ['/sbin/pfctl', '-E', '-a', 'com.apple/forge-code', '-f', '/Library/ForgeCode/firewall.rules'])
        self.assertEqual((read('sweep')['UserName'], read('sweep')['ProgramArguments']), ('forgecode', ['/Library/ForgeCode/run', 'sweep']))
        job = read(f'BASE={self.root}; trial do "a <b> & c"')
        self.assertEqual(job['UserName'], 'runner')
        self.assertEqual(job['ProgramArguments'][5:], ['/usr/bin/sudo', '-n', '-u', 'forgecode', f'{self.root}/run', 'do', 'a <b> & c'])
        (self.root / 'check/out').mkdir(parents=True)
        done = subprocess.run([*job['ProgramArguments'][:5], '/bin/sh', '-c', 'echo said; exit 7'])                       # the wrapper itself, with a harmless command
        self.assertEqual((done.returncode, (self.root / 'check/out/said').read_text(), (self.root / 'check/out/said.code').read_text()), (0, 'said\n', '7\n'))

    def test_an_answer_that_is_not_complete_proves_nothing(self):
        judge = lambda text, n: subprocess.run(['bash', '-c', f'source "{HERE}/account.sh"; set -euo pipefail; judge it "$1" "$2"', 'x', text, str(n)], capture_output=True).returncode
        self.assertEqual(judge('closed a\nclosed b\nend 2', 2), 0)
        for text in ('closed a\nend 1', 'closed a\nclosed b', 'closed a\nOPEN b\nend 2', 'closed a\nunclear 2 b\nend 2', ''):
            with self.subTest(text):
                self.assertNotEqual(judge(text, 2), 0)


if __name__ == '__main__':
    unittest.main()
