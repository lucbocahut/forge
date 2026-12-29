from copy import deepcopy
import unittest

from forge.factory.config import validate,policy,merge_mode,legacy_merge_policies,load
from forge.repository_merge_policy import ClientMergePolicy
from forge.settings import Settings,DEFAULT as SETTINGS_DEFAULT,digest
from tests import test_client_connections as connections


class PolicyModelTests(unittest.TestCase):
    def test_default_human_and_digest_scoped_to_immutable_repository_identity(self):
        config=validate({'repository_merge_policies':{'1':'auto'},'repository_verification':{
            'one/repo':[{'name':'CI','app_id':7}],'other/repo':[{'name':'Other','app_id':8}]}})
        before=policy(config,1,repository_name='one/repo')
        self.assertFalse(before['human_required']); self.assertEqual(merge_mode(config,2),'human')
        self.assertNotEqual(digest(before),digest(policy(config,3,repository_name='one/repo')))
        config['repository_merge_policies']['2']='auto'; config['repository_verification']['other/repo'][0]['name']='Changed'
        self.assertEqual(before,policy(config,1,repository_name='one/repo'))
        config['repository_merge_policies']['1']='human'
        self.assertNotEqual(digest(before),digest(policy(config,1,repository_name='one/repo')))
        with self.assertRaises(ValueError):merge_mode(config,'one/repo')

    def test_invalid_policy_does_not_become_an_automatic_mode(self):
        for policies in ({'one/repo':'auto'},{'01':'auto'},{'0':'auto'},{'1':False},{'1':[]},{'1':'automatic'}):
            with self.subTest(policies=policies),self.assertRaises(ValueError):validate({'repository_merge_policies':policies})

    def test_legacy_conversion_preserves_only_existing_explicit_auto_authority(self):
        repos=[{'id':1},{'id':2}]
        config=legacy_merge_policies({'merge_enabled':True,'human_required':False,'repository_merge_policies':{'2':'human'}},repos)
        self.assertEqual(config['repository_merge_policies'],{'1':'auto','2':'human'})
        self.assertEqual(merge_mode(config,3),'human')
        for old in ({},{'merge_enabled':False,'human_required':False},{'merge_enabled':True,'human_required':True}):
            self.assertEqual(legacy_merge_policies(old,repos)['repository_merge_policies'],{'1':'human','2':'human'})

class PolicyAuthorityTests(connections.Fixture):
    def setUp(self):
        super().setUp()
        self.settings=Settings(self.root,clock=lambda:self.now)
        self.settings.save_config({**deepcopy(SETTINGS_DEFAULT),'repositories':[{**self.target,'enabled':False}]})
        self.policy=ClientMergePolicy(self.settings,self.service)
        self.credentials=self.token()
        self.base={'repository':self.target,'instance':self.credentials['connection']['instance'],'generation':self.generation}
        self.bearer=self.credentials['access_token']

    def read(self):
        return self.policy.request(self.bearer,{**self.base,'action':'read'})

    def decision(self,mode='auto',request_id='a'*32):
        return {**self.base,'action':'set','mode':mode,'revision':self.read()['revision'],'request_id':request_id}

    def test_atomic_policy_receipt_replays_and_audits_the_verified_actor(self):
        request=self.decision(); answer=self.policy.request(self.bearer,request)
        self.assertEqual(answer['mode'],'auto');self.assertEqual(answer['source'],'explicit')
        self.assertEqual(self.policy.request(self.bearer,request),answer)
        with self.database.read_snapshot() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM client_operations WHERE kind='merge_policy'").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM configuration WHERE domain='runtime.json'").fetchone()[0],1)
            row=db.execute("SELECT operator_id,connection_id FROM operator_audit WHERE json_extract(details_json,'$.kind')='configuration_change' AND json_extract(details_json,'$.domain')='runtime.json'").fetchone()
            self.assertEqual(tuple(row),('123',self.credentials['connection']['id']))
        changed={**request,'mode':'human'}
        self.assertError('operation_conflict',lambda:self.policy.request(self.bearer,changed))

    def test_changed_runtime_and_revoked_grant_cannot_write(self):
        stale=self.decision()
        self.policy.request(self.bearer,{**stale,'mode':'human','request_id':'b'*32})
        self.assertError('revision_changed',lambda:self.policy.request(self.bearer,stale))
        request=self.decision(request_id='c'*32)
        self.service.revoke(self.session,self.credentials['connection']['id'])
        self.assertError('invalid_token',lambda:self.policy.request(self.bearer,request))
        self.assertEqual(merge_mode(load(self.root),321),'human')

    def test_preexisting_connection_capabilities_do_not_authorize_policy(self):
        self.request['capabilities']=['repositories:read','repositories:prepare','repositories:activate']
        token=self.token(); self.bearer=token['access_token']
        request=self.decision()
        self.assertError('insufficient_scope',lambda:self.policy.request(self.bearer,request))
        self.assertEqual(self.read()['mode'],'human')

    def test_repeated_same_mode_does_not_rewrite_configuration(self):
        self.policy.request(self.bearer,self.decision())
        self.policy.request(self.bearer,self.decision(request_id='b'*32))
        with self.database.read_snapshot() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM configuration WHERE domain='runtime.json'").fetchone()[0],1)
