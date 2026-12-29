"""Generate SQL from the gate authority registry."""
import argparse
from pathlib import Path

from .codes import GATES

START='-- BEGIN GENERATED GATE REGISTRY\n'
END='-- END GENERATED GATE REGISTRY\n'


def sql():
    rows=[]
    for code,gate in GATES.items():
        values={'kind':gate.kind,'priority':gate.priority,'release':gate.release,
                'unit_scope':int('unit' in gate.scopes),'member_scope':int('member' in gate.scopes),
                'candidate_scope':int('candidate' in gate.scopes),'job_scope':int('job' in gate.scopes),
                'owner':gate.owner,'public_status':gate.public_status}
        literal=lambda value: str(value) if type(value) is int else "'"+value.replace("'","''")+"'"
        rows.append('UPDATE gate_codes SET '+','.join(key+'='+literal(value) for key,value in values.items())+
                    ' WHERE code='+literal(code)+';')
    return START+'\n'.join(rows)+'\n'+END


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check',action='store_true')
    args=parser.parse_args()
    root=Path(__file__).resolve().parents[2]
    migration=root/'forge/store/schema/004_consolidation.sql'
    current=migration.read_text()
    before,body=current.split(START,1);_,after=body.split(END,1)
    expected=before+sql()+after
    if args.check:
        if current!=expected:
            parser.exit(1,'Gate registry outputs are stale; run python -m forge.store.gate_registry.\n')
    else:
        migration.write_text(expected)


if __name__=='__main__':main()
