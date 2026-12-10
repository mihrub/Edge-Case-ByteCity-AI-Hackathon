"""The deterministic fallback parser must compile every case exactly, or return None (never a wrong rule)."""
import json

import pytest

from app.rules.local_parser import parse
from tests.rule_cases import CASES


def canon(x):
    return json.dumps(x, sort_keys=True, ensure_ascii=False)


@pytest.mark.parametrize("name,text,expected", CASES, ids=[c[0] for c in CASES])
def test_local_parser_case(name, text, expected):
    got = parse(text)
    assert got is not None, "parser gave up"
    assert canon(got) == canon(expected)


@pytest.mark.parametrize("text", [
    "Please review this one carefully.",                                   # no outcome
    "If the risk score is high, decline it as mule activity.",            # no stop phrase
    "If the amount is 5000 or more, hold it and decline it as card testing and keep checking the rest.",  # 2 decisions
])
def test_local_parser_refuses(text):
    assert parse(text) is None
