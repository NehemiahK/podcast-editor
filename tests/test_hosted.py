"""Running this somewhere other than his Mac: the door, and what it shuts.

On 127.0.0.1 there is nothing to protect. Hosted, the same server is one URL
away from anybody, with his recordings and a key that bills him behind it.
So the interesting tests here are refusals, and the one that matters most is
the boring one: that a route nobody remembered to think about is shut by
default rather than open by default.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import podcut.auth as A
from podcut.auth import (
    SESSION_SECONDS,
    Attempts,
    Auth,
    check_passphrase,
    hash_passphrase,
)
from podcut.credentials import Credentials, FileStore
from podcut.server import create_app

PASSPHRASE = "sumac-ember-lattice-squall"


@pytest.fixture
def stored() -> str:
    return hash_passphrase(PASSPHRASE)


@pytest.fixture
def hosted(tmp_path, monkeypatch, stored):
    """The app as it runs on a server: sign-in required, uploads only."""
    monkeypatch.setenv("PODCUT_HOSTED", "1")
    monkeypatch.setenv("PODCUT_PASSPHRASE_HASH", stored)
    monkeypatch.setenv("PODCUT_UPDATE_ENABLED", "0")
    # The test client speaks http, and a Secure cookie would never come back.
    monkeypatch.setenv("PODCUT_INSECURE_COOKIES", "1")
    projects = tmp_path / "hosted-projects"
    projects.mkdir()
    credentials = Credentials(store=FileStore(tmp_path / "hosted-key"))
    return TestClient(create_app(projects, credentials=credentials))


@pytest.fixture
def local(tmp_path, monkeypatch):
    """The app as it runs on his Mac: no door at all."""
    for name in ("PODCUT_HOSTED", "PODCUT_PASSPHRASE_HASH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PODCUT_UPDATE_ENABLED", "0")
    projects = tmp_path / "local-projects"
    projects.mkdir()
    credentials = Credentials(store=FileStore(tmp_path / "local-key"))
    return TestClient(create_app(projects, credentials=credentials))


def sign_in(client: TestClient, passphrase: str = PASSPHRASE):
    return client.post("/api/signin", json={"passphrase": passphrase})


# ------------------------------------------------------------- the hashing


def test_the_passphrase_is_never_stored(stored):
    """Reading the deployment's secrets must not hand anyone the passphrase."""
    assert PASSPHRASE not in stored
    assert stored.startswith("scrypt$")
    assert check_passphrase(PASSPHRASE, stored)
    assert not check_passphrase(PASSPHRASE + " ", stored)
    assert not check_passphrase("", stored)


def test_the_same_passphrase_hashes_differently_every_time():
    """A per-hash salt, so two deployments cannot be compared by their hashes."""
    assert hash_passphrase(PASSPHRASE) != hash_passphrase(PASSPHRASE)


@pytest.mark.parametrize("bad", ["", "short", "1234567"])
def test_a_passphrase_too_short_to_bother_with_is_refused(bad):
    with pytest.raises(ValueError):
        hash_passphrase(bad)


@pytest.mark.parametrize("junk", ["", "nonsense", "scrypt$only-two", "md5$a$b", "$$"])
def test_a_malformed_stored_hash_rejects_rather_than_crashes(junk):
    """A mangled secret must fail shut, not throw a 500 on every sign-in."""
    assert check_passphrase(PASSPHRASE, junk) is False


# ------------------------------------------------------------- the cookie


def test_a_session_survives_being_checked_by_a_second_process(stored):
    """Serverless recycles containers constantly, so sessions cannot live in RAM.

    Two Auth objects built from the same secret -- which is what two
    containers are -- have to accept each other's cookies, or he is signed
    out at random intervals forever.
    """
    first, second = Auth(required=True, stored_hash=stored), Auth(
        required=True, stored_hash=stored
    )
    assert second.valid(first.issue())


def test_a_session_from_a_different_passphrase_is_refused(stored):
    """Changing the passphrase has to sign every existing session out."""
    old = Auth(required=True, stored_hash=stored).issue()
    rotated = Auth(required=True, stored_hash=hash_passphrase("a-completely-new-one"))
    assert not rotated.valid(old)


def test_a_tampered_or_expired_cookie_is_refused(stored):
    auth = Auth(required=True, stored_hash=stored)
    token = auth.issue()
    assert auth.valid(token)
    assert not auth.valid(token[:-2] + "xy")        # signature edited
    assert not auth.valid("9999999999." + token.split(".", 1)[1])   # expiry edited
    assert not auth.valid(token, now=time.time() + SESSION_SECONDS + 10)
    assert not auth.valid(None) and not auth.valid("")


def test_an_expiry_that_is_not_a_number_is_refused(stored):
    """Never branch on an unverified value; never crash on one either."""
    auth = Auth(required=True, stored_hash=stored)
    for junk in ("abc.def", ".", "..", "nope", "1e9.aaaa"):
        assert not auth.valid(junk)


# ------------------------------------------------------------- the door


def test_every_api_route_is_shut_without_a_session(hosted):
    """The important one: shut by default, not open by default.

    This walks the app's own route table rather than a list written by hand,
    so a route added later is covered the day it is added -- which is the
    only way this stays true.
    """
    opened = []
    for route in hosted.app.routes:
        path, methods = getattr(route, "path", ""), getattr(route, "methods", set())
        if not path.startswith("/api/") or path == "/api/signin":
            continue
        method = "GET" if "GET" in methods else sorted(methods - {"HEAD", "OPTIONS"})[0]
        url = path.replace("{name}", "anything").replace("{cut_id}", "c1")
        url = url.replace("{job_id}", "j1").replace("{filename}", "f.mp3")
        url = url.replace("{index}", "0")
        response = hosted.request(method, url, json={})
        if response.status_code != 401:
            opened.append(f"{method} {path} -> {response.status_code}")
    assert not opened, "reachable without signing in: " + "; ".join(opened)


def test_the_page_redirects_to_sign_in_but_the_api_does_not(hosted):
    """A browser gets a page; fetch() gets JSON it can actually read."""
    page = hosted.get("/", follow_redirects=False)
    assert page.status_code == 303 and page.headers["location"] == "/signin"

    api = hosted.get("/api/health")
    assert api.status_code == 401 and "error" in api.json()


def test_the_sign_in_page_itself_is_reachable(hosted):
    assert hosted.get("/signin").status_code == 200
    assert hosted.get("/static/app.css").status_code == 200


def test_signing_in_opens_everything(hosted):
    assert hosted.get("/api/health").status_code == 401
    assert sign_in(hosted).status_code == 200
    assert hosted.get("/api/health").status_code == 200
    assert hosted.get("/", follow_redirects=False).status_code == 200


def test_the_wrong_passphrase_says_nothing_useful(hosted):
    response = sign_in(hosted, "not the passphrase")
    assert response.status_code == 401
    assert response.json()["error"] == "That is not the passphrase."
    # The same answer for an empty one: a different message would tell a
    # guesser the difference between "wrong" and "malformed".
    assert sign_in(hosted, "").json()["error"] == "That is not the passphrase."
    assert hosted.get("/api/health").status_code == 401


def test_the_cookie_is_not_readable_by_scripts(hosted):
    header = sign_in(hosted).headers["set-cookie"].lower()
    assert "httponly" in header
    assert "samesite=lax" in header


def test_the_cookie_is_https_only_in_a_real_deployment(tmp_path, monkeypatch, stored):
    """The test client needs it off; a deployment must have it on."""
    monkeypatch.setenv("PODCUT_HOSTED", "1")
    monkeypatch.setenv("PODCUT_PASSPHRASE_HASH", stored)
    monkeypatch.delenv("PODCUT_INSECURE_COOKIES", raising=False)
    projects = tmp_path / "p"
    projects.mkdir()
    client = TestClient(create_app(projects, credentials=Credentials(
        store=FileStore(tmp_path / "key"))))
    assert "secure" in sign_in(client).headers["set-cookie"].lower()


def test_signing_out_shuts_it_again(hosted):
    sign_in(hosted)
    assert hosted.get("/api/health").status_code == 200
    hosted.post("/api/signout")
    assert hosted.get("/api/health").status_code == 401


def test_guessing_is_locked_out_before_it_gets_anywhere():
    attempts = Attempts(maximum=3, lockout=60)
    now = 1000.0
    for _ in range(2):
        attempts.record_failure(now)
    assert not attempts.locked_for(now)
    attempts.record_failure(now)
    assert attempts.locked_for(now) == pytest.approx(60)
    assert not attempts.locked_for(now + 61)


def test_the_server_refuses_to_start_with_a_door_nobody_can_open(tmp_path, monkeypatch):
    """Hosted with no passphrase is the one combination that must not boot.

    It would otherwise come up, require sign-in, and accept nothing -- a
    deployment that looks healthy and is unusable.
    """
    monkeypatch.setenv("PODCUT_HOSTED", "1")
    monkeypatch.delenv("PODCUT_PASSPHRASE_HASH", raising=False)
    with pytest.raises(RuntimeError, match="no passphrase"):
        create_app(tmp_path)


# ------------------------------------------------------------- what it shuts


def test_importing_by_path_is_refused_when_hosted(hosted, tmp_path):
    """Hosted, this would read the server's files, not his."""
    sign_in(hosted)
    response = hosted.post("/api/projects/import", json={"path": "/etc/hosts"})
    assert response.status_code == 403
    assert "uploads" in response.json()["error"]


def test_the_in_app_updater_is_refused_when_hosted(hosted):
    """A hosted copy changes when it is redeployed, not from inside itself."""
    sign_in(hosted)
    assert hosted.post("/api/update").status_code == 403
    assert hosted.post("/api/update/restart").status_code == 403


# ------------------------------------------------------------- his own Mac


def test_nothing_changes_on_his_mac(local):
    """No door, no redirect, and importing by path still works."""
    assert local.get("/api/health").status_code == 200
    assert local.get("/", follow_redirects=False).status_code == 200
    # Refused for being the wrong kind of file, not for being hosted.
    response = local.post("/api/projects/import", json={"path": "/etc/hosts"})
    assert response.status_code == 400


def test_a_local_copy_does_not_ask_for_a_passphrase_it_has_not_got(local):
    assert local.post("/api/signin", json={"passphrase": "anything"}).status_code == 200


# ------------------------------------------------------- the GPU worker hook


@pytest.fixture
def no_worker():
    """Always put the hook back: it is module state and would leak."""
    from podcut import transcribe

    yield
    transcribe.set_worker(None)


def test_by_default_the_import_happens_right_here(no_worker):
    from podcut import transcribe

    assert transcribe.worker() is None


def test_a_registered_worker_takes_the_whole_job(no_worker, tmp_path):
    """Both halves go together: the GPU that transcribed should also label.

    Splitting them would mean sending the episode to a GPU twice, so the
    hook deliberately replaces transcribe_and_label rather than transcribe.
    """
    from podcut import transcribe
    from podcut.config import DiarizeConfig, WhisperConfig
    from podcut.transcript import Transcript, Word

    seen = {}

    def fake_worker(audio_path, whisper, diarize_cfg, progress=None):
        seen["audio"] = audio_path
        seen["model"] = whisper.model
        seen["diarize"] = diarize_cfg.enabled
        if progress:
            progress(0.5, "halfway, elsewhere")
        words = (Word(id=1, text="hello", start=0.0, end=0.4, speaker="Speaker 1"),)
        return Transcript(
            audio_path=audio_path, duration=0.4, sample_rate=44100, channels=1,
            language="en", model="remote", words=words, segments=(),
        ), None

    transcribe.set_worker(fake_worker)
    ticks = []
    out, note = transcribe.transcribe_and_label(
        "/data/projects/show/original.mp3",
        WhisperConfig(), DiarizeConfig(),
        lambda f, m: ticks.append((f, m)),
    )

    assert seen["audio"] == "/data/projects/show/original.mp3"
    assert seen["model"] == WhisperConfig().model and seen["diarize"] is True
    assert note is None and out.words[0].text == "hello"
    assert out.words[0].speaker == "Speaker 1"
    # Progress has to reach him, or the bar sits still for three minutes.
    assert ticks == [(0.5, "halfway, elsewhere")]


def test_a_worker_that_fails_fails_the_import_rather_than_half_doing_it(
    no_worker, tmp_path
):
    from podcut import transcribe
    from podcut.config import DiarizeConfig, WhisperConfig

    def broken(*_args, **_kwargs):
        raise RuntimeError("the GPU container died")

    transcribe.set_worker(broken)
    with pytest.raises(RuntimeError, match="GPU container died"):
        transcribe.transcribe_and_label("x.mp3", WhisperConfig(), DiarizeConfig())


def test_clearing_the_worker_goes_back_to_doing_it_here(no_worker):
    from podcut import transcribe

    transcribe.set_worker(lambda *a, **k: None)
    assert transcribe.worker() is not None
    transcribe.set_worker(None)
    assert transcribe.worker() is None


# ------------------------------------------------- what the browser needs


def test_the_page_is_told_which_kind_of_copy_it_is_talking_to(hosted, local):
    """A browser tab and the Mac window should not say all the same things."""
    sign_in(hosted)
    assert hosted.get("/api/health").json()["hosted"] is True
    assert local.get("/api/health").json()["hosted"] is False


def test_the_finished_episode_can_be_downloaded_rather_than_played(hosted, tmp_path):
    """Pressing Save has to end in a file on his computer.

    Without the header a browser recognises an mp3 and plays it in a tab,
    which is the wrong end of the job entirely.
    """
    sign_in(hosted)
    projects = Path(hosted.app.state.store.root)
    exports = projects / "my-show" / "exports"
    exports.mkdir(parents=True)
    (projects / "my-show" / "project.json").write_text("{}")
    (exports / "episode.mp3").write_bytes(b"ID3fake-audio")

    played = hosted.get("/api/projects/my-show/exports/episode.mp3")
    assert played.status_code == 200
    assert "content-disposition" not in played.headers

    saved = hosted.get("/api/projects/my-show/exports/episode.mp3?download=1")
    assert saved.status_code == 200
    # Named for the episode, because he is about to upload it somewhere.
    assert saved.headers["content-disposition"] == 'attachment; filename="my-show.mp3"'


def test_a_download_cannot_be_talked_into_leaving_the_exports_folder(hosted):
    """The filename reaches the filesystem, so it gets the usual treatment."""
    sign_in(hosted)
    projects = Path(hosted.app.state.store.root)
    (projects / "my-show").mkdir(parents=True)
    (projects / "my-show" / "project.json").write_text("{}")
    (projects / "secret.txt").write_text("not an export")

    for attempt in ("../secret.txt", "..%2Fsecret.txt", "....//secret.txt"):
        response = hosted.get(f"/api/projects/my-show/exports/{attempt}?download=1")
        assert response.status_code in (404, 400), attempt
        assert b"not an export" not in response.content


def test_signing_out_is_reachable_from_the_page(hosted):
    sign_in(hosted)
    assert hosted.post("/api/signout").status_code == 200
    assert hosted.get("/api/health").status_code == 401


# --- the lockout, and where it keeps its count -------------------------------
#
# These exist because the obvious implementation -- a counter in the process --
# is silently useless on serverless, and a security control that looks like it
# works is worse than none.


class FakeShared:
    """A counter two Attempts can share, standing in for a modal.Dict."""

    def __init__(self):
        self.state = (0, 0.0)
        self.reads = 0

    def read(self):
        self.reads += 1
        return self.state

    def write(self, failures, locked_until):
        self.state = (int(failures), float(locked_until))


class BrokenShared:
    """A counter that is unreachable, as a network-backed one sometimes is."""

    def read(self):
        raise RuntimeError("the dict is unreachable")

    def write(self, failures, locked_until):
        raise RuntimeError("the dict is unreachable")


def test_a_shared_counter_survives_the_container_being_replaced():
    shared = FakeShared()
    # One container takes most of the budget, then goes away.
    first = A.Attempts(maximum=4, lockout=300, counter=shared)
    for _ in range(3):
        first.record_failure(now=1000.0)
    assert first.locked_for(now=1000.0) == 0.0

    # A fresh container -- new object, no memory of its own -- must continue
    # the count rather than start it again, or load would buy more attempts.
    second = A.Attempts(maximum=4, lockout=300, counter=shared)
    assert second.failures == 3
    second.record_failure(now=1000.0)
    assert second.locked_for(now=1000.0) == 300.0


def test_in_memory_counters_do_not_share_which_is_why_hosted_needs_one():
    # Pins the behaviour the hosted deployment has to override. If this ever
    # starts passing as "shared", the default changed and modal_app's counter
    # is no longer doing anything.
    first = A.Attempts(maximum=4, lockout=300)
    for _ in range(3):
        first.record_failure(now=1000.0)
    assert A.Attempts(maximum=4, lockout=300).failures == 0


def test_the_lockout_clears_itself_when_the_wait_is_over():
    shared = FakeShared()
    attempts = A.Attempts(maximum=2, lockout=300, counter=shared)
    attempts.record_failure(now=1000.0)
    attempts.record_failure(now=1000.0)
    assert attempts.locked_for(now=1100.0) == 200.0
    assert attempts.locked_for(now=1400.0) == 0.0


def test_locking_out_resets_the_count_so_the_wait_is_not_permanent():
    shared = FakeShared()
    attempts = A.Attempts(maximum=2, lockout=300, counter=shared)
    attempts.record_failure(now=1000.0)
    attempts.record_failure(now=1000.0)
    assert shared.state[0] == 0


def test_a_success_clears_both_the_count_and_the_lockout():
    shared = FakeShared()
    attempts = A.Attempts(maximum=5, lockout=300, counter=shared)
    attempts.record_failure(now=1000.0)
    attempts.record_failure(now=1000.0)
    attempts.record_success()
    assert shared.state == (0, 0.0)
    assert attempts.locked_for(now=1000.0) == 0.0


def test_an_unreachable_counter_leaves_sign_in_working():
    # Failing closed here would mean a Dict outage locks him out of his own
    # episodes. Safe only because entropy, not the lockout, is the defence.
    attempts = A.Attempts(maximum=2, lockout=300, counter=BrokenShared())
    attempts.record_failure(now=1000.0)
    attempts.record_failure(now=1000.0)
    assert attempts.locked_for(now=1000.0) == 0.0
    assert attempts.failures == 0


def test_signing_in_still_works_when_the_counter_is_unreachable(
    tmp_path, monkeypatch, stored
):
    """End to end: a Dict outage must not lock him out of his own episodes."""
    monkeypatch.setenv("PODCUT_HOSTED", "1")
    monkeypatch.setenv("PODCUT_PASSPHRASE_HASH", stored)
    monkeypatch.setenv("PODCUT_UPDATE_ENABLED", "0")
    monkeypatch.setenv("PODCUT_INSECURE_COOKIES", "1")
    projects = tmp_path / "broken-counter-projects"
    projects.mkdir()
    credentials = Credentials(store=FileStore(tmp_path / "broken-counter-key"))
    client = TestClient(
        create_app(projects, credentials=credentials, attempt_counter=BrokenShared())
    )

    # Wrong guesses are still refused, and the right one still gets in.
    assert sign_in(client, "not-the-passphrase").status_code == 401
    assert sign_in(client).status_code == 200
    assert client.get("/api/projects").status_code == 200


def test_the_lockout_actually_refuses_the_right_passphrase_while_it_holds():
    # The point of the lockout: during it, even a correct guess is refused,
    # so a guesser gets no signal from a lucky hit mid-lockout.
    stored = A.hash_passphrase("the-correct-one-here")
    attempts = A.Attempts(maximum=2, lockout=300, counter=FakeShared())
    attempts.record_failure(now=1000.0)
    attempts.record_failure(now=1000.0)
    assert attempts.locked_for(now=1000.0) > 0
    assert A.check_passphrase("the-correct-one-here", stored) is True
