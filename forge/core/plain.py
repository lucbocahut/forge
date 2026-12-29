"""Text a person reads: nothing hidden in it, a quote that stays a quote, and no technical knowledge needed."""
import re

# Python calls these printable, but they show as nothing.
BLANK = re.compile('[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0f\uffa0\U000e0100-\U000e01ef]')
QUOTES = re.compile('["\u201c-\u201f\u00ab\u00bb\u2033\u2034\u2036\u2037\u2057\u02ba\u02ee\u05f4\u275d\u275e\u2e42\u301d-\u301f\uff02\U0001f676-\U0001f678]'
                    "|['\u2018-\u201b\u2032\u2035\u02b9\u02bc\uff07]{2,}")

TECHNICAL = (
    ('a commit id', re.compile(r'\b(?:(?=[0-9a-f]*\d)[0-9a-f]{7,64}|[0-9a-f]{40}|[0-9a-f]{64})\b', re.I)),
    ('an issue number', re.compile(
        r'#\s*\d|\bGH-\d|\b(issues?|tickets?|PRs?|pull requests?)\s+(number\s+|no\.?\s*)?\d', re.I)),
    # Any slash: a path needs no extension.
    ('a path', re.compile(
        r'[/\\]|(^|\s)\.\w|\w\.(py|js|jsx|ts|tsx|json|toml|ya?ml|md|sql|sh|html|css|swift|go|rs|lock|db)\b', re.I)),
    ('code marks', re.compile(r'[`{}<>\[\]|]|\w_\w|\w\(\)|::|==|(^|\s)--?[a-z]|\n', re.I)),
)


def clean(text, lines=False):
    """Words from a worker or GitHub without control, reordering or invisible characters: one line, unless `lines`."""
    def shown(line):
        return ''.join(' ' if c.isspace() else c for c in BLANK.sub('', line) if c.isspace() or c.isprintable())
    text = str(text or '')
    return '\n'.join(map(shown, text.splitlines())) if lines else ' '.join(shown(text).split())


def uncoded(text):
    """The same words without the marks that only say "this is code": `greet()` is greet."""
    return re.sub(r'(?<=\w)\(\)', '', str(text or '').replace('`', ''))


def quote(text):
    """Words Forge did not write always stand between quotation marks, and nothing in them can close these."""
    return '"' + re.sub("'{2,}", "'", QUOTES.sub("'", clean(text))) + '"'


def technical(text):
    """Name what a person should not have to read in this text, or None."""
    return next((name for name, pattern in TECHNICAL if pattern.search(text)), None)
