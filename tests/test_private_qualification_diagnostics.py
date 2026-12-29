"""Private failure evidence survives cleanup without entering public reports."""
import base64
from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from forge import qualification_diagnostics as evidence


class PrivateQualificationDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.job = dict(id='qualification-job', role='review', runner_config={'provider': 'codex'})
        self.notes = dict(id=self.job['id'], role='review', candidate={'key': 'candidate'})
        self.message = 'Schema failure: private provider detail'
        self.capture = dict(result=None, execution=dict(running=False, exit_code=1, oom_killed=False),
            execution_envelope=dict(version=1, attempt=self.job['id'], harness_status='provider_error',
                                    exit_code=1, provider_error={'code': 'unknown'}),
            logs=json.dumps({'type':'turn.failed','error':{'message':self.message}}))

    def retain(self, capture=None, **kwargs):
        return evidence.retain(self.root, capture or self.capture, self.job, self.notes,
                               source_revision='a'*40, image='sha256:'+'b'*64, **kwargs)

    def test_only_matching_sealed_final_provider_failure_is_retained(self):
        for change in ('job','exit','running','oom','result','completed','model','harness','provider'):
            with self.subTest(change=change):
                capture = deepcopy(self.capture); job = deepcopy(self.job)
                if change=='job':capture['execution_envelope']['attempt']='another-job'
                if change=='exit':capture['execution']['exit_code']=2
                if change=='running':capture['execution']['running']=True
                if change=='oom':capture['execution']['oom_killed']=True
                if change=='result':capture['result']={}
                if change=='completed':capture['logs']+='\n'+json.dumps({'type':'turn.completed'})
                if change=='model':capture['logs']=json.dumps({'type':'item.completed','item':{'type':'agent_message','text':self.message}})
                if change=='harness':capture['execution_envelope']['harness_status']='ok'
                if change=='provider':job['runner_config']['provider']='claude'
                self.assertIsNone(evidence.terminal_error(capture,job))
        self.assertFalse((self.root/'state').exists())

    def test_retained_tail_error_observation_still_uses_terminal_failure(self):
        # The public diagnostic lists nonterminal observations only. Seeing
        # `error` there does not mean the sealed failure lacked turn.failed.
        self.capture['logs'] = '\n'.join(map(json.dumps, [
            {'type': 'thread.started'}, {'type': 'turn.started'},
            {'type': 'error', 'message': 'intermediate error'},
            {'type': 'turn.failed', 'error': {'message': self.message}},
        ]))
        self.assertEqual(evidence.terminal_error(self.capture, self.job)['message'], self.message)
        self.capture['logs'] = json.dumps({'type': 'error', 'message': self.message})
        self.assertIsNone(evidence.terminal_error(self.capture, self.job))

    def test_private_bounds_and_symlink_refusal(self):
        self.capture['logs']=json.dumps({'type':'turn.failed','error':{'message':'x'*12000}})
        identifier=self.retain()
        record=json.loads(evidence.read(self.root,identifier))
        self.assertEqual(len(record['terminal_error']['message']),evidence.MAX_MESSAGE)
        self.assertTrue(record['terminal_error']['truncated'])
        target=evidence.directory(self.root)/identifier
        target.unlink();target.symlink_to(self.root/'external')
        with self.assertRaises(OSError):evidence.read(self.root,identifier)
        target.unlink();target.parent.rmdir();target.parent.symlink_to(self.root)
        with self.assertRaises(RuntimeError):self.retain()

    def test_record_is_immutable_and_oversized_schema_is_not_written(self):
        fixed=SimpleNamespace(hex='c'*32)
        with patch.object(evidence.uuid,'uuid4',return_value=fixed):
            identifier=self.retain();before=evidence.read(self.root,identifier)
            with self.assertRaises(FileExistsError):self.retain()
            self.assertEqual(evidence.read(self.root,identifier),before)
        with patch('forge.factory.harness.schema',return_value={'description':'x'*evidence.MAX_SCHEMA}):
            with self.assertRaises(ValueError):self.retain()

    def installation(self, identifier):
        installation=Mock();installation.journal.read.return_value={}
        installation.host.rpc.return_value={'ok':True,'content':base64.b64encode(evidence.read(self.root,identifier)).decode()}
        return installation
