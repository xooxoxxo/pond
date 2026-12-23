import hashlib
import json
from pathlib import Path

import pytest

from mailbox.project_keys import base_slug, name_key, shorten, similar
from mailbox.tests import gen_project_vectors
from mailbox.tests.gen_project_vectors import KEYS, SIMILAR, SLUGS


@pytest.mark.parametrize("raw,key", [row[1:] for row in KEYS], ids=[row[0] for row in KEYS])
def test_name_key(raw, key):
    assert name_key(raw) == key


@pytest.mark.parametrize("key,slug", [row[1:] for row in SLUGS], ids=[row[0] for row in SLUGS])
def test_base_slug(key, slug):
    assert base_slug(key) == slug


SLUG_CASES = [case for case in gen_project_vectors.cases()["cases"] if case["kind"] == "slug"]


def test_the_vectors_include_the_hashed_slugs():
    assert {case["input"] for case in SLUG_CASES} >= {"\U0001f41f\U0001f41f", "\u65e5\u672c"}


@pytest.mark.parametrize("case", SLUG_CASES, ids=lambda case: case["name"])
def test_every_slug_vector(case):
    assert base_slug(case["input"]) == case["slug"]


def test_base_slug_with_nothing_left_hashes_the_key():
    assert base_slug("\U0001f41f\U0001f41f") == "project-" + hashlib.sha256("\U0001f41f\U0001f41f".encode()).hexdigest()[:8]
    assert base_slug("\u65e5\u672c").startswith("project-") and len(base_slug("\u65e5\u672c")) == 16


@pytest.mark.parametrize("a,b,why", [row[1:] for row in SIMILAR], ids=[row[0] for row in SIMILAR])
def test_similar(a, b, why):
    assert similar(a, b) == why and similar(b, a) == why


@pytest.mark.parametrize("raw,shown", [
    ("Leasekey", "Leasekey"), ("  Acme  ", "Acme"), ("Line one\nLine two\nthree", "Line one"),
    ("a" * 200, "a" * 59 + "\u2026"), ("\n\nAcme", "Acme"),
])
def test_shorten(raw, shown):
    assert shorten(raw) == shown


def test_the_tables_hold_the_planned_cases():
    assert [row[1:] for row in KEYS] == [
        ("Leasekey", "leasekey"), ("leasekey", "leasekey"), ("Fish Pond", "fish-pond"), ("fish-pond", "fish-pond"),
        ("Fish_Pond", "fish-pond"), ("Fish \u2013 Pond", "fish-pond"), ("--Fish--", "fish"), ("Fish\nPond", "fish-pond"),
        ("Fish\u00a0Pond", "fish-pond"), ("\uff26\uff49\uff53\uff48", "fish"), ("Stra\u00dfe", "strasse"),
        ("\u1e9e", "ss"), ("\u039f\u0394\u039f\u03a3", "\u03bf\u03b4\u03bf\u03c3"), ("\ufb01sh", "fish"),
        ("C", "c"), ("C++", "c++"), ("Caf\u00e9", "caf\u00e9"), ("a/b", "a/b"), ("a + b", "a-+-b"),
        ("Acme \u2014 Site, Shop", "acme-site,-shop"), ("\U0001f41f Pond", "\U0001f41f-pond"),
        ("\u2014", "\u2014"), ("  \u2014  ", "\u2014"), ("", ""), ("a\x1cb", "a\x1cb"),
    ]
    assert [row[1:] for row in SLUGS] == [
        ("acme-site,-shop", "acme-site-shop"), ("caf\u00e9", "cafe"), ("c++", "c"), ("strasse", "strasse"),
        ("a" * 39 + "-bcd", "a" * 39), ("abc-" + "d" * 50, "abc"), ("x" * 45, "x" * 40),
    ]
    assert [row[1:] for row in SIMILAR] == [
        ("Acme", "Acme \u2014 Site, Shop", "prefix"), ("Acme", "Acme: Site", "prefix"), ("Acme", "Acme / Site", "prefix"),
        ("Acme", "Acme - Site", "prefix"), ("Acme", "Acmeco", None), ("Ab", "Ab \u2014 Site", None),
        ("Caf\u00e9", "Cafe", "alike"), ("C", "C++", None), ("Fish Pond", "Fishpond", "alike"), ("Acme", "Fish Pond", None),
        ("Acme", "Acme\x1c-\x1cSite", None),
    ]


def test_case_names_are_unique():
    names = [case["name"] for case in gen_project_vectors.cases()["cases"]]
    assert len(names) == len(set(names))


def test_vectors_file_is_generated():
    on_disk = Path(__file__).with_name("project-fold-vectors.json").read_text(encoding="utf-8")
    assert on_disk == json.dumps(gen_project_vectors.cases(), ensure_ascii=False, indent=2) + "\n"
