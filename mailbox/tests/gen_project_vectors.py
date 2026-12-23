"""Build the cross-client cases for project name folding, keys and suggestions.

Run it to write mailbox/tests/project-fold-vectors.json; test_project_keys.py checks
the file on disk matches and reads the same tables.
"""

import hashlib
import json
from pathlib import Path

# (case name, name as typed, folded name)
KEYS = [
    ("capitalised", "Leasekey", "leasekey"),
    ("lower case", "leasekey", "leasekey"),
    ("space", "Fish Pond", "fish-pond"),
    ("hyphen", "fish-pond", "fish-pond"),
    ("underscore", "Fish_Pond", "fish-pond"),
    ("spaced en dash", "Fish \u2013 Pond", "fish-pond"),
    ("dashes at both ends", "--Fish--", "fish"),
    ("line break", "Fish\nPond", "fish-pond"),
    ("no-break space", "Fish\u00a0Pond", "fish-pond"),
    ("full-width letters", "\uff26\uff49\uff53\uff48", "fish"),
    ("sharp s", "Stra\u00dfe", "strasse"),
    ("capital sharp s", "\u1e9e", "ss"),
    ("Greek capitals", "\u039f\u0394\u039f\u03a3", "\u03bf\u03b4\u03bf\u03c3"),
    ("fi ligature", "\ufb01sh", "fish"),
    ("single letter", "C", "c"),
    ("plus signs", "C++", "c++"),
    ("accent kept", "Caf\u00e9", "caf\u00e9"),
    ("slash kept", "a/b", "a/b"),
    ("spaced plus", "a + b", "a-+-b"),
    ("em dash and comma", "Acme \u2014 Site, Shop", "acme-site,-shop"),
    ("emoji", "\U0001f41f Pond", "\U0001f41f-pond"),
    ("only a dash", "\u2014", "\u2014"),
    ("spaced dash only", "  \u2014  ", "\u2014"),
    ("empty", "", ""),
    ("file separator is not a separator", "a\x1cb", "a\x1cb"),
]

# (case name, folded name, base key)
SLUGS = [
    ("punctuation dropped", "acme-site,-shop", "acme-site-shop"),
    ("accent dropped", "caf\u00e9", "cafe"),
    ("plus signs dropped", "c++", "c"),
    ("plain", "strasse", "strasse"),
    ("cut back to a dash", "a" * 39 + "-bcd", "a" * 39),
    ("cut back to an early dash", "abc-" + "d" * 50, "abc"),
    ("cut with no dash", "x" * 45, "x" * 40),
]

# (case name, folded name) whose base key is the hash form
HASHED = [
    ("two fish emoji", "\U0001f41f\U0001f41f"),
    ("Japanese", "\u65e5\u672c"),
]

# (case name, a, b, why)
SIMILAR = [
    ("em dash suffix", "Acme", "Acme \u2014 Site, Shop", "prefix"),
    ("colon suffix", "Acme", "Acme: Site", "prefix"),
    ("slash suffix", "Acme", "Acme / Site", "prefix"),
    ("hyphen suffix", "Acme", "Acme - Site", "prefix"),
    ("longer word", "Acme", "Acmeco", None),
    ("prefix too short", "Ab", "Ab \u2014 Site", None),
    ("accent", "Caf\u00e9", "Cafe", "alike"),
    ("too short to match", "C", "C++", None),
    ("space removed", "Fish Pond", "Fishpond", "alike"),
    ("different names", "Acme", "Fish Pond", None),
    ("information separators are not spaces", "Acme", "Acme\x1c-\x1cSite", None),
]


def hashed_slug(key):
    return "project-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]


def cases():
    result = []
    for name, raw, key in KEYS:
        result.append({"name": f"key: {name}", "kind": "key", "input": raw, "key": key})
    for name, key, slug in SLUGS + [(name, key, hashed_slug(key)) for name, key in HASHED]:
        result.append({"name": f"slug: {name}", "kind": "slug", "input": key, "slug": slug, "clients": ["pond"]})
    for name, a, b, why in SIMILAR:
        result.append({"name": f"similar: {name}", "kind": "similar", "a": a, "b": b, "why": why,
                       "clients": ["pond"]})
    return {"pond": "1.19.0", "cases": result}


def main():
    Path(__file__).with_name("project-fold-vectors.json").write_text(
        json.dumps(cases(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
