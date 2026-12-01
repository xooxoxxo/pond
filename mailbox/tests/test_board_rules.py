import json
from pathlib import Path

import pytest

from mailbox.board_rules import validate_control, validate_message, validate_reply
from mailbox.tests.gen_board_vectors import cases


def test_generated_vectors_match_disk():
    assert json.loads(Path(__file__).with_name("board-vectors.json").read_text()) == cases()


@pytest.mark.parametrize("case", cases()["cases"], ids=lambda case: case["name"])
def test_shared_board_rule(case):
    if case["kind"] == "control":
        errors = validate_control(case["input"])
    elif case["kind"] == "message":
        errors = validate_message(case["input"])
    else:
        errors = validate_reply(case["control"], case["input"])
    assert (errors == []) is case["valid"], errors
