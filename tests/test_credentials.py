"""The API key store and the saved settings.

The thing being protected here is that the key never leaks: not into the
process list, not into a world-readable file, and not back to the page.
"""

from __future__ import annotations

import json
import os
import stat

import pytest

from podcut.credentials import Credentials, FileStore, check
from podcut.prefs import DEFAULT_MODEL, MODELS, Prefs, reference_cost_usd

FAKE = "sk-ant-api03-0000000000000000000000000000TEST"


@pytest.fixture
def creds(tmp_path):
    return Credentials(store=FileStore(tmp_path / "keys" / "api-key"), env={})


# ---------------------------------------------------------------- storage


def test_a_key_round_trips(creds):
    assert creds.read() is None
    assert creds.source() is None
    creds.save(FAKE)
    assert creds.read() == FAKE
    assert creds.source() == "file"
    creds.forget()
    assert creds.read() is None


def test_the_hint_is_four_characters_not_the_key(creds):
    creds.save(FAKE)
    hint = creds.hint()
    assert hint == "TEST"
    assert hint not in ("", None)
    assert len(hint) == 4
    assert hint not in FAKE[:-4], "the hint must not reveal the body of the key"


def test_the_key_file_is_not_readable_by_anyone_else(creds):
    creds.save(FAKE)
    mode = stat.S_IMODE(os.stat(creds.store.path).st_mode)
    assert mode == 0o600, f"expected owner-only, got {mode:o}"


def test_overwriting_a_key_leaves_only_the_new_one(creds):
    creds.save(FAKE)
    creds.save(FAKE[:-4] + "NEW1")
    assert creds.read().endswith("NEW1")
    assert creds.store.path.read_text().count("sk-ant") == 1


@pytest.mark.parametrize("bad", ["", "   ", "short", "has spaces in it here", "two\nlines" + "x" * 20])
def test_rubbish_is_refused_before_it_is_stored(creds, bad):
    with pytest.raises(ValueError):
        creds.save(bad)
    assert creds.read() is None


def test_the_environment_wins_over_a_stored_key(tmp_path):
    store = FileStore(tmp_path / "api-key")
    creds = Credentials(store=store, env={"ANTHROPIC_API_KEY": "sk-ant-from-the-env-00000000"})
    creds.store.write(FAKE)
    assert creds.read().endswith("00000000")
    assert creds.source() == "environment"


def test_a_blank_environment_variable_is_not_a_key(tmp_path):
    creds = Credentials(store=FileStore(tmp_path / "api-key"), env={"ANTHROPIC_API_KEY": "   "})
    assert creds.read() is None
    assert creds.source() is None


def test_a_missing_store_is_not_an_error(tmp_path):
    assert Credentials(store=FileStore(tmp_path / "nope" / "api-key"), env={}).read() is None


# ---------------------------------------------------------------- checking


class FakeClient:
    def __init__(self, error: Exception | None = None):
        self.error = error
        self.calls = []

    class _Messages:
        def __init__(self, outer):
            self.outer = outer

        def create(self, **kwargs):
            self.outer.calls.append(kwargs)
            if self.outer.error:
                raise self.outer.error
            return object()

    @property
    def messages(self):
        return self._Messages(self)


def test_checking_a_working_key_costs_one_token():
    client = FakeClient()
    ok, message = check(FAKE, DEFAULT_MODEL, client=client)
    assert ok and message == "The key works."
    assert client.calls[0]["max_tokens"] == 1


@pytest.mark.parametrize(
    "error, expected",
    [
        (RuntimeError("Error code: 401 authentication_error"),
         "That key was not accepted. Check it was copied in full."),
        (RuntimeError("your credit balance is too low"),
         "The key works, but the account has no credit left."),
        (RuntimeError("Connection error"), "Could not reach the internet to check the key."),
    ],
)
def test_check_failures_are_explained_plainly(error, expected):
    ok, message = check(FAKE, DEFAULT_MODEL, client=FakeClient(error))
    assert not ok
    assert message == expected


def test_checking_with_no_key_at_all():
    ok, message = check(None, DEFAULT_MODEL)
    assert not ok and "No key" in message


# ---------------------------------------------------------------- prefs


def test_prefs_round_trip(tmp_path):
    path = tmp_path / "settings.json"
    Prefs(model="claude-haiku-5-5", loudnorm=False, trim_silence=False).save(path)
    loaded = Prefs.load(path)
    assert (loaded.model, loaded.loudnorm, loaded.trim_silence) == ("claude-haiku-5-5", False, False)


@pytest.mark.parametrize("content", ["", "not json at all", "[]", '{"model": "gpt-9"}'])
def test_a_broken_settings_file_falls_back_to_defaults(tmp_path, content):
    """Settings are never worth losing an episode over."""
    path = tmp_path / "settings.json"
    path.write_text(content)
    assert Prefs.load(path).model == DEFAULT_MODEL


def test_missing_settings_file_is_defaults(tmp_path):
    assert Prefs.load(tmp_path / "nothing.json").to_dict() == Prefs().to_dict()


def test_every_model_has_a_price_and_an_honest_ordering():
    costs = [reference_cost_usd(m) for m in MODELS]
    assert costs == sorted(costs), "the window lists them cheapest first"
    assert all(c > 0 for c in costs)
    assert all(m["label"] and m["blurb"] for m in MODELS)
    assert DEFAULT_MODEL in {m["id"] for m in MODELS}


def test_a_seventy_minute_episode_costs_pennies():
    """If this ever fails, the wording in the UI and README needs revisiting."""
    by_id = {m["id"]: reference_cost_usd(m) for m in MODELS}
    assert by_id["claude-haiku-5-5"] < 0.02
    assert by_id[DEFAULT_MODEL] < 0.25
    assert by_id["claude-opus-5-5"] < 0.50


# ------------------------------------------------------- the CLI's key wiring
#
# `Settings.from_env()` only reads ANTHROPIC_API_KEY, but the window saves the
# key in the Keychain. The AI pass ran from the terminal without it and died
# inside the SDK with "could not resolve authentication method" -- while
# `podcut doctor` cheerfully reported a key was saved, because it reads the
# Keychain directly and never builds a client. These two cover that gap.


def test_the_cli_fills_in_the_stored_key(tmp_path, monkeypatch):
    from podcut.cli import _with_stored_key
    from podcut.config import Settings

    store = FileStore(tmp_path / "api-key")
    store.write("sk-ant-api03-0000000000000000000000000000TEST")
    monkeypatch.setattr(
        "podcut.credentials.default_store", lambda *a, **k: store
    )
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    settings = _with_stored_key(Settings.from_env())
    assert settings.llm.api_key == "sk-ant-api03-0000000000000000000000000000TEST"


def test_an_explicit_key_is_not_overwritten(tmp_path, monkeypatch):
    """A key in the environment stays put: it is the more deliberate one."""
    from dataclasses import replace

    from podcut.cli import _with_stored_key
    from podcut.config import Settings

    store = FileStore(tmp_path / "api-key")
    store.write("sk-ant-api03-0000000000000000000000000000FILE")
    monkeypatch.setattr(
        "podcut.credentials.default_store", lambda *a, **k: store
    )

    base = Settings.from_env()
    given = replace(base, llm=replace(base.llm, api_key="sk-ant-explicit"))
    assert _with_stored_key(given).llm.api_key == "sk-ant-explicit"


def test_no_stored_key_leaves_the_settings_alone(tmp_path, monkeypatch):
    from podcut.cli import _with_stored_key
    from podcut.config import Settings

    monkeypatch.setattr(
        "podcut.credentials.default_store",
        lambda *a, **k: FileStore(tmp_path / "nothing" / "api-key"),
    )
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert _with_stored_key(Settings.from_env()).llm.api_key is None
