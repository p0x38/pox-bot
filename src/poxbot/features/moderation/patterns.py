
import re

_DISALLOWED_SLUR_VARIANTS = (
    r"n[\W_]*[e3][\W_]*g[\W_]*[a@4]"
    r"|n[\W_]*[i1!|][\W_]*g[\W_]*[a@4]"
    r"|n[\W_]*[e3][\W_]*g[\W_]*[a@4][\W_]*z[\W_]*[i1!|][\W_]*n[\W_]*[s5]"
)

DISALLOWED_CONTENT_RE = re.compile(
    rf"(?<![\w])(?:{_DISALLOWED_SLUR_VARIANTS})(?![\w])",
    re.IGNORECASE,
)

SERVER_NAME_ABUSE_RE = re.compile(
    rf"(?<![a-z0-9])(?:"
    rf"{_DISALLOWED_SLUR_VARIANTS}"
    r"|white[\W_]*monkey"
    r"|black[\W_]*monkey"
    r"|n[\W_]*\*{3,}"
    r")(?![a-z0-9])",
    re.IGNORECASE,
)
