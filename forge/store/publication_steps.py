"""The steps of one publication: what may be sent, what was sent, what GitHub showed.

Every step pins its exact request before it is sent, and counts the attempt first.
Who may publish is decided by a subclass, in `_ready`.
"""
import json
import math
import re
import time

from ..factory import source_inputs
from .canonical import _json
from .models import IdempotencyConflict, TransitionError
from .runtime import writable


def retry_policy(reliability=None):
    config=reliability or {}
    return {'retry_seconds':config.get('retry_seconds',30),'retry_cap':config.get('effect_retry_cap_seconds',900),
            'max_attempts':config.get('effect_max_attempts',8),'uncertainty_seconds':config.get('effect_uncertainty_seconds',900)}


def effect_due(row, now):
    return row['retry_at'] is None or row['retry_at']<=now


def admit_send_in(row, now, *, reliability=None):
    policy=retry_policy(reliability)
    if not effect_due(row,now):
        raise TransitionError('effect retry is not due')
    if (row['escalation_at'] is not None or row['attempts']>=policy['max_attempts']
        or row['uncertain_since'] is not None and now-row['uncertain_since']>=policy['uncertainty_seconds']):
        raise TransitionError('effect requires owned reconciliation before another send')


def target_identity(value):
    fields={'repository_id','repository','branch','base_branch','expected_head_oid','pull_number','app_id','strategy','signing_qualified','authorization'}
    if not isinstance(value,dict) or set(value)!=fields:raise TransitionError('Publication target has unsupported fields')
    if any(type(value[key]) is not int or value[key]<=0 for key in ('repository_id','app_id')):raise TransitionError('Publication requires repository and App identity')
    if not isinstance(value['repository'],str) or not source_inputs.REPOSITORY.fullmatch(value['repository']):raise TransitionError('Publication repository is invalid')
    for field in ('branch','base_branch'):
        ref=value[field]
        if (not isinstance(ref,str) or not ref or len(ref)>240 or ref.startswith(('-','/')) or ref.endswith(('/','.','.lock'))
                or any(c in ref for c in ('..','@{','//','\\','~','^',':','?','*','[')) or any(ord(c)<=32 or ord(c)==127 for c in ref)):
            raise TransitionError('Publication branch is invalid')
    if value['branch']==value['base_branch']:raise TransitionError('Publisher cannot write the target branch')
    if value['expected_head_oid'] is not None and not re.fullmatch('[0-9a-f]{40}',str(value['expected_head_oid'])):raise TransitionError('Publication requires an exact prior head')
    if value['pull_number'] is not None and (type(value['pull_number']) is not int or value['pull_number']<=0):raise TransitionError('Publication PR identity is invalid')
    if value['strategy'] not in ('pending','rest','graphql') or type(value['signing_qualified']) is not bool:raise TransitionError('Publication strategy is unqualified')
    authorization=value['authorization']
    if authorization is not None and (not isinstance(authorization,dict) or set(authorization)!={'kind','branch','expected_head_oid','pull_number','author','replace_ref'}
            or authorization['kind'] not in ('forge_owned','ownership_transfer') or type(authorization['replace_ref']) is not bool
            or any(authorization[key]!=value[key] for key in ('branch','expected_head_oid','pull_number'))):
        raise TransitionError('Publication ownership authorization is invalid')
    if authorization is not None:
        author=authorization['author']
        if (not isinstance(author,dict) or set(author)!={'id','login','type'} or type(author['id']) is not int or author['id']<=0
                or not isinstance(author['login'],str) or not author['login'] or author['type'] not in ('Bot','User')):
            raise TransitionError('Publication author identity is invalid')
    if (value['expected_head_oid'] is not None or value['pull_number'] is not None) and authorization is None:
        raise TransitionError('Existing publication requires recorded ownership authorization')
    return dict(value)


class PublicationSteps:
    def __init__(self,store,*,clock=time.time,reliability=None):
        self.store,self.clock=store,clock
        self.policy=retry_policy(reliability)
        self.reliability=reliability or {}

    def _ready(self,db,row):
        """Refuse unless the owner of this publication may still publish it."""
        raise NotImplementedError

    def get(self,identifier):
        with self.store.read_snapshot() as db:
            row=db.execute('SELECT * FROM publication_intents WHERE id=?',(identifier,)).fetchone()
            if row is None:raise KeyError(identifier)
            value=dict(row)
            for key in ('input_manifest','output','target','report','claim'):value[key]=json.loads(value.pop(key+'_json') or 'null')
            value['steps']={item['key']:{**dict(item),'receipt':json.loads(item['receipt_json'] or 'null')}
                for item in db.execute('SELECT * FROM publication_steps WHERE intent_id=?',(identifier,))}
            receipt=db.execute('SELECT receipt_json FROM publication_receipts WHERE intent_id=?',(identifier,)).fetchone()
            value['receipt']=json.loads(receipt[0]) if receipt else None
            return value

    def pending(self,*,limit=20):
        with self.store.read_snapshot() as db:
            return [row[0] for row in db.execute("SELECT id FROM publication_intents WHERE status IN('pending','working','uncertain') ORDER BY updated_at,id LIMIT ?",(limit,))]

    def admitted(self,identifier):
        with self.store.read_snapshot() as db:
            row=db.execute('SELECT * FROM publication_intents WHERE id=?',(identifier,)).fetchone()
            if row is None:raise KeyError(identifier)
            self._ready(db,row)
            return True

    def prepare_step(self,identifier,key,request):
        digest=source_inputs.digest(request)
        with self.store.write() as db:
            writable(db)
            row=db.execute('SELECT * FROM publication_steps WHERE intent_id=? AND key=?',(identifier,key)).fetchone()
            if row:
                if row['request_digest']!=digest:raise IdempotencyConflict('Publication step request changed')
                return dict(row)
            db.execute("INSERT INTO publication_steps(intent_id,key,request_digest,status,created_at,updated_at) VALUES(?,?,?,'prepared',?,?)",(identifier,key,digest,self.clock(),self.clock()))
        return self.get(identifier)['steps'][key]

    def claim_step(self,identifier,key,*,repeat_safe=False):
        with self.store.write() as db:
            writable(db)
            intent=db.execute('SELECT * FROM publication_intents WHERE id=?',(identifier,)).fetchone()
            if intent is None or intent['status'] not in ('pending','working','uncertain'):raise TransitionError('Publication is not runnable')
            self._ready(db,intent)
            row=db.execute('SELECT * FROM publication_steps WHERE intent_id=? AND key=?',(identifier,key)).fetchone()
            if row is None or row['status']=='confirmed':raise TransitionError('Publication step is not pending')
            if row['status']=='sending' and not repeat_safe:raise TransitionError('Uncertain publication requires read-back before another send')
            admit_send_in(row,self.clock(),reliability=self.reliability)
            delay=min(self.policy['retry_cap'],self.policy['retry_seconds']*2**min(row['attempts'],20))
            db.execute("UPDATE publication_steps SET status='sending',attempts=attempts+1,retry_at=?,uncertain_since=COALESCE(uncertain_since,?),updated_at=? WHERE intent_id=? AND key=?",
                (self.clock()+delay,self.clock(),self.clock(),identifier,key))
            db.execute("UPDATE publication_intents SET status='working',version=version+1,updated_at=? WHERE id=?",(self.clock(),identifier))

    def record_step(self,identifier,key,receipt,*,resume=True):
        if not isinstance(receipt,dict) or len(_json(receipt).encode())>65536:raise TransitionError('Publication step needs bounded read-back')
        with self.store.write() as db:
            writable(db)
            row=db.execute('SELECT * FROM publication_steps WHERE intent_id=? AND key=?',(identifier,key)).fetchone()
            if row is None:raise TransitionError('Publication step was not prepared')
            if row['status']=='confirmed':
                if row['receipt_json']!=_json(receipt):raise IdempotencyConflict('Publication receipt changed')
                return
            db.execute("UPDATE publication_steps SET status='confirmed',receipt_json=?,retry_at=NULL,updated_at=? WHERE intent_id=? AND key=?",(_json(receipt),self.clock(),identifier,key))
            if resume:db.execute("UPDATE publication_intents SET status='pending',version=version+1,updated_at=? WHERE id=? AND status NOT IN('superseded','confirmed')",(self.clock(),identifier))

    def refused_step(self,identifier,key):
        """A definite rate-limit refusal can retry after its durable backoff."""
        with self.store.write() as db:
            writable(db)
            db.execute("UPDATE publication_steps SET status='refused',updated_at=? WHERE intent_id=? AND key=? AND status='sending'",
                       (self.clock(),identifier,key))
        return self.uncertain(identifier,key)

    def uncertain(self,identifier,key):
        with self.store.write() as db:
            writable(db)
            row=db.execute('SELECT * FROM publication_steps WHERE intent_id=? AND key=?',(identifier,key)).fetchone()
            if row is None:raise TransitionError('Publication step was not sent')
            exhausted=row['attempts']>=self.policy['max_attempts'] or self.clock()-(row['uncertain_since'] if row['uncertain_since'] is not None else self.clock())>=self.policy['uncertainty_seconds']
            status='blocked' if exhausted else 'uncertain'
            claim=_json({'code':'publication_uncertain','step':key}) if exhausted else None
            db.execute('UPDATE publication_intents SET status=?,claim_json=?,version=version+1,updated_at=? WHERE id=?',(status,claim,self.clock(),identifier))
            if exhausted:db.execute('UPDATE publication_steps SET escalation_at=? WHERE intent_id=? AND key=?',(self.clock(),identifier,key))
        return {'status':status}

    def block(self,identifier,claim):
        if not isinstance(claim,dict) or len(_json(claim).encode())>8192:raise TransitionError('Publication claim exceeds bound')
        with self.store.write() as db:
            writable(db)
            db.execute("UPDATE publication_intents SET status='blocked',claim_json=?,version=version+1,updated_at=? WHERE id=? AND status!='confirmed'",(_json(claim),self.clock(),identifier))
        return {'status':'blocked','claim':claim}

    def confirm(self,identifier,receipt):
        with self.store.write() as db:
            writable(db)
            row=db.execute('SELECT * FROM publication_intents WHERE id=?',(identifier,)).fetchone()
            if row is None:raise KeyError(identifier)
            prior=db.execute('SELECT receipt_json FROM publication_receipts WHERE intent_id=?',(identifier,)).fetchone()
            if prior:
                if json.loads(prior[0])!=receipt:raise IdempotencyConflict('Publication confirmation changed')
                return
            self._ready(db,row)
            output=json.loads(row['output_json']);target=json.loads(row['target_json'])
            expected=dict(intent_id=identifier,job_id=row['job_id'],output_digest=row['output_digest'],
                          repository_id=target['repository_id'],branch=target['branch'],base_oid=output['source_input']['base_oid'],
                          tree_oid=output['tree_oid'],app_id=target['app_id'],bundle_digest=output['bundle_digest'],
                          source_input_digest=output['source_input_digest'],facts_digest=output['facts_digest'])
            if (not isinstance(receipt,dict) or any(receipt.get(k)!=v for k,v in expected.items())
                    or receipt.get('verified') is not True or receipt.get('exact_ref') is not True or receipt.get('exact_pr') is not True
                    or not re.fullmatch('[0-9a-f]{40}',str(receipt.get('head_oid')))
                    or type(receipt.get('pull_number')) is not int or receipt['pull_number']<=0
                    or type(receipt.get('observed_at')) not in (int,float) or not math.isfinite(receipt['observed_at'])
                    or not self.clock()-60<=receipt['observed_at']<=self.clock()):
                raise TransitionError('Publication receipt does not prove the exact candidate')
            if target['pull_number'] is not None and receipt['pull_number']!=target['pull_number']:raise TransitionError('Publication changed its approved PR')
            prior=db.execute('SELECT receipt_json FROM publication_receipts WHERE intent_id=?',(identifier,)).fetchone()
            if prior:
                if json.loads(prior[0])!=receipt:raise IdempotencyConflict('Publication confirmation changed')
                return
            db.execute('INSERT INTO publication_receipts VALUES(?,?,?)',(identifier,_json(receipt),self.clock()))
            db.execute("UPDATE publication_intents SET status='confirmed',version=version+1,updated_at=? WHERE id=?",(self.clock(),identifier))
