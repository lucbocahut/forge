"""Explicit transport approval and delegation scope for membership decisions."""
from contextlib import nullcontext
from unittest.mock import Mock,patch
import unittest
import uuid

from forge.delivery_actions import ClientDelivery
from forge.client_connections import ConnectionError
from tests import test_member_operator as members


class DeliveryScopeTests(unittest.TestCase):
    setUp=members.MemberOperatorTests.setUp
    command=members.MemberOperatorTests.command
    compose=members.MemberOperatorTests.compose
    manifest=members.MemberOperatorTests.manifest
    clean=members.MemberOperatorTests.clean
    plan=members.MemberOperatorTests.plan
    setup_actions=members.MemberOperatorTests.setup_actions

    def test_cli_checks_repository_identity_and_named_capability_before_queueing(self):
        self.setup_actions()
        clients=Mock();clients.authorize.return_value={'id':'client','operator':{'id':42}}
        clients.effect_guard.side_effect=lambda *args:nullcontext()
        service=ClientDelivery('/unused',clients)
        base={'repository':{'id':1,'name':'example/repo'},'instance':'instance','generation':1,'key':'issue-0'}
        with patch('forge.delivery_actions.selected_service',return_value=self.actions):
            preview=service.request('token',{**base,'action':'inspect'})
            self.assertEqual(clients.authorize.call_args.args[2],'repositories:read')
            value={**base,'action':'drop','revision':preview['revision'],'membership':preview['delivery']['decision'],'reason':'Split','request_id':str(uuid.uuid4())}
            service.request('token',value)
            self.assertEqual(clients.authorize.call_args.args[2],'repositories:triage')
            with self.assertRaises(ConnectionError):
                service.request('token',{**base,'repository':{'id':2,'name':'example/other'},'action':'inspect'})
        with self.store.read_snapshot() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM issue_action_requests').fetchone()[0],1)

    def test_revoked_grant_cannot_replay_a_pending_membership_decision(self):
        self.setup_actions()
        clients=Mock();clients.authorize.side_effect=ConnectionError('revoked','Connection revoked',403)
        with patch('forge.delivery_actions.selected_service') as selected,self.assertRaises(ConnectionError):
            ClientDelivery('/unused',clients).request('token',{'repository':{'id':1,'name':'example/repo'},'instance':'instance','generation':1,'key':'issue-0','action':'drop','revision':'old','membership':{},'reason':'Split','request_id':str(uuid.uuid4())})
        selected.assert_not_called()
