"""The worker image, server and CI build one checksum-pinned SQLite."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile
import unittest
from unittest.mock import Mock, patch

from forge import host_update
from forge.store.db import qualified_sqlite
from forge.store.migration import runtime

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('build_sqlite', ROOT / 'deploy/runner/build_sqlite.py')
builder = importlib.util.module_from_spec(spec); spec.loader.exec_module(builder)


class SqlitePinTests(unittest.TestCase):
    def test_every_consumer_reads_the_same_qualified_pin(self):
        pin = json.loads((ROOT / 'deploy/runner/sqlite.json').read_text())
        self.assertTrue(qualified_sqlite(tuple(int(part) for part in pin['version'].split('.'))))
        self.assertEqual((runtime.VERSION, runtime.SOURCE_URL, runtime.SOURCE_SHA), (pin['version'], pin['url'], pin['sha256']))
        self.assertEqual(builder.PIN, pin)
        workflow = (ROOT / '.github/workflows/ci.yml').read_text()
        self.assertIn('deploy/runner/build_sqlite.py', workflow)
        for name in ('.github/workflows/ci.yml', 'deploy/runner/Dockerfile', 'forge/store/migration/runtime.py'):
            self.assertNotIn(pin['sha256'], (ROOT / name).read_text(), name)
        # Changing the pin must rebuild and requalify the worker image.
        for name in ('deploy/runner/sqlite.json', 'deploy/runner/build_sqlite.py'):
            self.assertIn(name, host_update.RUNNER_INPUTS)

    def test_wrong_source_never_reaches_a_build_command(self):
        run = Mock()
        with self.assertRaisesRegex(SystemExit, 'pinned checksum'):
            builder.build('/unused', '/unused/lib', run=run, download=lambda *a, **k: io.BytesIO(b'wrong'))
        run.assert_not_called()

    def test_build_installs_into_the_requested_library_directory(self):
        archive = io.BytesIO()
        directory = builder.PIN['url'].rsplit('/', 1)[1].removesuffix('.tar.gz')
        with tarfile.open(fileobj=archive, mode='w:gz') as contents:
            member = tarfile.TarInfo(directory + '/configure'); member.size = 1
            contents.addfile(member, io.BytesIO(b'x'))
        source = archive.getvalue()
        run = Mock()
        with patch.dict(builder.PIN, sha256=hashlib.sha256(source).hexdigest()):
            builder.build('/prefix', '/prefix/lib/arch', run=run, download=lambda *a, **k: io.BytesIO(source))
        self.assertIn('--libdir=/prefix/lib/arch', run.call_args_list[0].args[0])
        self.assertEqual([call.args[0][0] for call in run.call_args_list], ['./configure', 'make', 'make'])
        self.assertTrue(all(call.kwargs['check'] for call in run.call_args_list))


if __name__ == '__main__':
    unittest.main()
