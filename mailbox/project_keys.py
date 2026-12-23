"""Pure helpers for project names: folding, fixed keys and merge suggestions.

`name_key` folds a name so that names a person would call the same project compare
equal. `base_slug` turns a folded name into the ASCII key a project keeps for life
(the store adds `-2`, `-3`… when a different folded name holds it). `similar` says
whether two names look like one project and why. `shorten` gives the one line shown.
"""

import hashlib
import re
import unicodedata
from typing import Optional

# The Unicode White_Space characters, and `_`. Every character of category Pd also
# separates; `_separates` checks that.
SEPARATORS = frozenset(
    [chr(c) for c in range(0x09, 0x0E)]
    + ["\u0020", "\u0085", "\u00a0", "\u1680"]
    + [chr(c) for c in range(0x2000, 0x200B)]
    + ["\u2028", "\u2029", "\u202f", "\u205f", "\u3000", "_"]
)

SLUG_LENGTH = 40
SHOWN_LENGTH = 60
SUGGEST_MIN = 3

_WHITE = "".join(sorted(SEPARATORS - {"_"}))
_WS = "[" + re.escape(_WHITE) + "]"
_NOT_WS = "[^" + re.escape(_WHITE) + "]"
# Not `\s`: Python's also matches U+001C–U+001F, which are not White_Space.
_SUFFIX = re.compile(
    f"^{_WS}+[\u2010-\u2015\u2212-]{_WS}+{_NOT_WS}|^{_WS}*[:/]{_WS}*{_NOT_WS}"
)


def _separates(char):
    return char in SEPARATORS or unicodedata.category(char) == "Pd"


def _fold(name):
    return unicodedata.normalize("NFKC", name).casefold()


def _unaccent(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text) if unicodedata.category(c) != "Mn")


def name_key(name: str) -> str:
    out = []
    for char in _fold(name):
        if _separates(char):
            if not out or out[-1] != "-":
                out.append("-")
        else:
            out.append(char)
    key = "".join(out).strip("-")
    return key if key else name.strip()


def base_slug(key: str) -> str:
    slug = re.sub("[^a-z0-9]+", "-", _unaccent(key).lower()).strip("-")
    if len(slug) > SLUG_LENGTH:
        cut = slug[:SLUG_LENGTH]
        if slug[SLUG_LENGTH] != "-" and "-" in cut:
            cut = cut[: cut.rindex("-")]
        slug = cut.strip("-")
    if not slug:
        slug = "project-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]
    return slug


def skeleton(name: str) -> str:
    return "".join(c for c in _unaccent(_fold(name)) if c.isalnum())


def prefix_fold(name: str) -> str:
    """What `similar` compares for "prefix": the name, trimmed of white space, folded."""
    return _fold(name.strip(_WHITE))


def similar(a: str, b: str) -> Optional[str]:
    fa, fb = prefix_fold(a), prefix_fold(b)
    short = a
    if len(fb) < len(fa):
        fa, fb, short = fb, fa, b
    if fb.startswith(fa) and len(skeleton(short)) >= SUGGEST_MIN and _SUFFIX.match(fb[len(fa):]):
        return "prefix"
    if name_key(a) != name_key(b) and skeleton(a) == skeleton(b) and len(skeleton(a)) >= SUGGEST_MIN:
        return "alike"
    return None


def shorten(name: str) -> str:
    line = next((line.strip() for line in name.splitlines() if line.strip()), "")
    if len(line) > SHOWN_LENGTH:
        line = line[: SHOWN_LENGTH - 1] + "\u2026"
    return line
