"""One check for text a person reads: nothing in it may need technical knowledge."""
import re

TECHNICAL = (
    ('a commit id', re.compile(r'\b(?:(?=[0-9a-f]*\d)[0-9a-f]{7,64}|[0-9a-f]{40}|[0-9a-f]{64})\b', re.I)),
    ('an issue number', re.compile(
        r'#\s*\d|\bGH-\d|\b(issues?|tickets?|PRs?|pull requests?)\s+(number\s+|no\.?\s*)?\d', re.I)),
    # Any slash: a path needs no extension.
    ('a path', re.compile(
        r'[/\\]|(^|\s)\.\w|\w\.(py|js|jsx|ts|tsx|json|toml|ya?ml|md|sql|sh|html|css|swift|go|rs|lock|db)\b', re.I)),
    ('code marks', re.compile(r'[`{}<>\[\]|]|\w_\w|\w\(\)|::|==|(^|\s)--?[a-z]|\n', re.I)),
)


def technical(text):
    """Name what a person should not have to read in this text, or None."""
    return next((name for name, pattern in TECHNICAL if pattern.search(text)), None)
