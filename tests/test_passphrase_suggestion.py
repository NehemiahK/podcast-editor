"""The suggested passphrase, which is what actually guards a hosted copy.

The sign-in lockout cannot be leaned on when the web container autoscales
(podcut.auth.Attempts says why), so the entropy of the thing these tests
check is the real defence. Hence a test asserting a number of bits: if
someone later shortens the suggestion to be friendlier to type, that is a
security change and should fail here rather than pass quietly.
"""

from __future__ import annotations

import importlib.util
import math
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "set_passphrase.py"


@pytest.fixture(scope="module")
def script():
    spec = importlib.util.spec_from_file_location("set_passphrase", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_suggestion_is_worth_at_least_36_bits(script):
    """At ~16 scrypt checks a second per container, 36 bits is centuries.

    Four words off this list was 25 bits, which is 18 days -- found, not
    guessed at. The margin above 36 is deliberate slack for a faster machine.
    """
    space = math.perm(len(script.WORDS), script.SUGGESTED_WORDS)
    assert math.log2(space) >= 36


def test_no_word_repeats_within_one_suggestion(script):
    for _ in range(500):
        words = script.suggest().split("-")
        assert len(words) == script.SUGGESTED_WORDS
        assert len(set(words)) == len(words)


def test_suggestions_differ_from_each_other(script):
    """Catches a stubbed or seeded generator that returns one value."""
    assert len({script.suggest() for _ in range(50)}) > 45


def test_the_wordlist_has_no_duplicates(script):
    """A duplicate would silently cost entropy the bits test assumes."""
    assert len(script.WORDS) == len(set(script.WORDS))


def test_every_word_survives_being_typed_by_hand(script):
    """He types this once per device. Nothing ambiguous or shifted."""
    for word in script.WORDS:
        assert word.isascii() and word.islower() and word.isalpha(), word
        assert len(word) >= 4, word


def test_the_floor_for_a_hand_written_passphrase_is_not_trivial(script):
    assert script.MINIMUM_LENGTH >= 12


def test_the_printed_modal_command_is_one_that_actually_runs(script, tmp_path):
    """`pip install modal` in a venv leaves no `modal` on the PATH.

    Printing a bare `modal` meant the one copy-pasteable line in the setup
    failed with "command not found" at the step where someone is handling a
    60-character hash and least able to tell a typo from a real error.
    """
    command = script.modal_command()
    if command != "modal":
        assert Path(command).exists(), command
        assert Path(command).name == "modal"


def test_it_falls_back_to_bare_modal_when_there_is_no_venv(script, monkeypatch):
    """Someone with modal installed globally still gets a usable line."""
    monkeypatch.setattr(
        script, "__file__", str(Path("/nonexistent/scripts/set_passphrase.py"))
    )
    assert script.modal_command() == "modal"
