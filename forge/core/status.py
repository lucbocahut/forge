"""The one comment that shows a Work on its issue, for people who follow it from GitHub.

It says what the board says, from the same data. Nobody can answer or approve by
replying to it.
"""
import re

from .plain import clean

PLACES = {'planned': 'Planned', 'building': 'Building', 'checking': 'Checking', 'waiting': 'Waiting for a person'}
OUTCOMES = {'merged': 'Merged', 'dropped': 'Dropped'}
CHECKS = {'tests': 'Tests', 'review': 'Review', 'security': 'Security', 'mac': 'Mac build'}
VERDICTS = {'pending': 'not yet', 'pass': 'passed', 'changes': 'changes needed', 'ask': 'a person decides'}
QUIET = {**VERDICTS, 'ask': 'not yet'}


def text(work, *, public):
    """`work` is one entry of board(). In a public repository: no finding, question, problem text or details."""
    lines = [f"**{OUTCOMES.get(work['outcome']) or PLACES[work['state']]}**: {literal(work['goal'])}", '']
    if work['state'] != 'finished':
        lines.append('Next: ' + _next(work))
    if work['pull_url']:
        lines.append('Pull request: ' + work['pull_url'])
        words = QUIET if public else VERDICTS
        lines += ['', *(f'- {CHECKS[name]}: {words[verdict]}' for name, verdict in work['checks'].items() if verdict)]
        if work.get('tests_note'):
            lines.append('- Tests: ' + work['tests_note'])
    if work.get('why'):
        lines += ['', work['why']]
    if work['problem']:
        lines += ['', 'Forge is fixing this.' + ('' if public else ' ' + literal(work['problem']))]
    if work['ask'] and public:
        lines += ['', 'A question is waiting on the board.']
    elif work['ask']:
        ask = work['ask']
        lines += ['', literal(ask['about']), '', f"**{literal(ask['question'])}**", '',
                  *(f"- **{literal(a['label'])}**: {literal(a['then'])}" for a in ask['answers']),
                  '', f"If nobody answers: {literal(ask['if_silent'])}", 'Answer on the Forge board.']
    return '\n'.join(lines)


def _next(work):
    if work['ask']:
        return 'a person answers.'
    if work['run']:
        return f"a worker is busy ({work['run']['template']})."
    if work['state'] == 'planned' and not work['approved']:
        return 'a person approves it.'
    return 'a person merges it.' if work.get('why') else 'Forge.'


def literal(value):
    """Text from an issue or a worker shows literally: it must not notify anyone, link anywhere, or pass for a
    marker or a part of this comment."""
    text = re.sub(r'([\\`*_~\[\]])', r'\\\1', clean(value).replace('&', '&amp;').replace('<', '&lt;'))
    text = re.sub(r'^(\d*)([-+>.)]|#(?=\s|$))', r'\1\\\2', text)  # What would start a list, a heading or a quote.
    # GitHub links these by itself, also when escaped. An invisible space keeps them apart.
    return re.sub(r'@|[#:$](?=\S)|\bwww(?=\.)|\bGH(?=-\d)', '\\g<0>\u200b', text, flags=re.I)
