"""The local API.

These tests exist to pin two things the UI depends on and that are easy to
break: that every editing endpoint returns the whole recomputed plan (the page
never has to guess), and that the audio endpoint speaks HTTP Range properly
(without it the <audio> element cannot seek on a 70-minute file).
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pytest

from podcut.envelope import Envelope
from podcut.project import Project
from podcut.credentials import Credentials, FileStore
from podcut.server import create_app, friendly_error, safe_name

from .conftest import build_transcript, evenly_spaced

fastapi_testclient = pytest.importorskip("fastapi.testclient")
TestClient = fastapi_testclient.TestClient


SR = 16000
FAKE_KEY = "sk-ant-api03-0000000000000000000000000000TEST"


@pytest.fixture
def workspace(tmp_path):
    """A projects root holding one project: silence, 10 words, an envelope."""
    root = tmp_path / "projects"
    root.mkdir()

    transcript = build_transcript(evenly_spaced(10), duration=7.0)
    source = tmp_path / "ep.wav"
    from podcut.audio import write_wav

    # Quiet noise, not pure silence: snapping needs something to measure.
    rng = np.random.default_rng(7)
    samples = (rng.standard_normal(int(7.0 * SR)) * 1e-3).astype(np.float32)
    write_wav(samples, SR, source)

    project = Project.create(source, root / "ep")
    transcript.save(project.transcript_path)
    Envelope.from_samples(samples, SR).save(project.envelope_path)
    return root


@pytest.fixture
def credentials(tmp_path):
    """A key store of our own. Never the developer's real Keychain."""
    return Credentials(store=FileStore(tmp_path / "keys" / "api-key"), env={})


@pytest.fixture
def client(workspace, credentials):
    with TestClient(create_app(workspace, credentials)) as c:
        yield c


def plan_of(client) -> dict:
    return client.get("/api/projects/ep/plan").json()


# ---------------------------------------------------------------- basics


def test_health_reports_the_projects_root(client, workspace):
    body = client.get("/api/health").json()
    assert body["projects_root"] == str(workspace)
    assert "snap_window_ms" in body["splice"]


def test_project_list_and_open(client):
    listed = client.get("/api/projects").json()
    assert [p["name"] for p in listed] == ["ep"]
    assert listed[0]["has_transcript"] is True
    assert listed[0]["n_words"] == 10

    opened = client.get("/api/projects/ep").json()
    plan = opened["plan"]
    assert plan["original_seconds"] == pytest.approx(7.0)
    # Nothing is cut, but pause trimming runs regardless, so the episode is
    # already shorter. The plan must attribute that to pauses and not to cuts,
    # or the UI cannot explain where the time went.
    assert plan["cuts"] == []
    assert plan["cut_seconds"] == 0.0
    assert plan["pause_seconds"] > 0.5
    assert plan["n_pauses"] > 0
    assert plan["edited_seconds"] == pytest.approx(
        7.0 - plan["pause_seconds"], abs=0.05
    )


def test_transcript_round_trips(client):
    body = client.get("/api/projects/ep/transcript").json()
    assert [w["text"] for w in body["words"]][:3] == ["w1", "w2", "w3"]
    assert body["segments"], "the page groups words into paragraphs by segment"


def test_unknown_project_is_404(client):
    assert client.get("/api/projects/nope/plan").status_code == 404


@pytest.mark.parametrize("name", ["../../etc", "..", "", "   ", "a/../b"])
def test_project_names_that_could_escape_the_root_are_refused(name):
    with pytest.raises(Exception):
        safe_name(name)


@pytest.mark.parametrize("name", ["./..", "../ep", "~/ep"])
def test_awkward_names_come_back_harmless(name, tmp_path):
    """Refusing is one safe answer; so is a name that cannot leave the root."""
    cleaned = safe_name(name)
    assert ".." not in cleaned
    assert (tmp_path / cleaned).resolve().parent == tmp_path.resolve()


def test_ordinary_project_names_survive():
    assert safe_name("My Episode 3.1") == "My Episode 3.1"
    assert safe_name("a/b") == "a_b"            # no separator left
    assert safe_name("  Ep 2  ") == "Ep 2"


# ---------------------------------------------------------------- editing


def test_adding_a_cut_returns_the_whole_recomputed_plan(client):
    before = plan_of(client)
    body = client.post(
        "/api/projects/ep/cuts", json={"start_word_id": 3, "end_word_id": 5}
    ).json()

    assert len(body["cuts"]) == 1
    cut = body["cuts"][0]
    assert cut["source"] == "user"
    assert cut["text"] == "w3 w4 w5"
    assert cut["start_seconds"] == pytest.approx(2.0)

    assert body["cut_seconds"] > 1.0
    assert body["edited_seconds"] < before["edited_seconds"] - 1.0
    assert body["can_undo"] is True
    assert body["undo_label"]


def test_cuts_survive_a_restart(client, workspace, credentials):
    client.post("/api/projects/ep/cuts", json={"start_word_id": 3, "end_word_id": 5})
    with TestClient(create_app(workspace, credentials)) as fresh:
        assert len(plan_of(fresh)["cuts"]) == 1


def test_disabling_a_cut_restores_the_length(client):
    full = plan_of(client)["edited_seconds"]
    cut_id = client.post(
        "/api/projects/ep/cuts", json={"start_word_id": 3, "end_word_id": 5}
    ).json()["cuts"][0]["id"]

    off = client.post(f"/api/projects/ep/cuts/{cut_id}/enabled", json={"enabled": False}).json()
    assert off["cuts"][0]["enabled"] is False
    assert off["cut_seconds"] == 0.0
    assert off["edited_seconds"] == pytest.approx(full, abs=1e-6)

    on = client.post(f"/api/projects/ep/cuts/{cut_id}/enabled", json={"enabled": True}).json()
    assert on["edited_seconds"] < full


def test_undo_redo_round_trip(client):
    full = plan_of(client)["edited_seconds"]
    client.post("/api/projects/ep/cuts", json={"start_word_id": 3, "end_word_id": 5})

    undone = client.post("/api/projects/ep/undo").json()
    assert undone["cuts"] == []
    assert undone["cut_seconds"] == 0.0
    assert undone["edited_seconds"] == pytest.approx(full, abs=1e-6)
    assert undone["can_redo"] is True

    redone = client.post("/api/projects/ep/redo").json()
    assert len(redone["cuts"]) == 1
    assert redone["edited_seconds"] < full


def test_restore_all_disables_every_cut_and_is_undoable(client):
    client.post("/api/projects/ep/cuts", json={"start_word_id": 2, "end_word_id": 3})
    client.post("/api/projects/ep/cuts", json={"start_word_id": 7, "end_word_id": 8})

    body = client.post("/api/projects/ep/restore-all").json()
    assert all(c["enabled"] is False for c in body["cuts"])
    assert body["cut_seconds"] == 0.0

    back = client.post("/api/projects/ep/undo").json()
    assert any(c["enabled"] for c in back["cuts"])


def test_bad_cut_requests_are_rejected(client):
    assert client.post("/api/projects/ep/cuts", json={"start_word_id": 3}).status_code == 400
    assert client.post(
        "/api/projects/ep/cuts", json={"start_word_id": 3, "end_word_id": 9999}
    ).status_code == 400
    assert client.post(
        "/api/projects/ep/cuts/nosuchid/enabled", json={"enabled": False}
    ).status_code == 404


def test_instructions_are_saved(client, workspace):
    client.put("/api/projects/ep/instructions", json={"text": "cut the long intro"})
    assert client.get("/api/projects/ep").json()["instructions"] == "cut the long intro"


# ---------------------------------------------------------------- audio


def test_audio_serves_byte_ranges(client):
    whole = client.get("/api/projects/ep/audio")
    assert whole.status_code == 200
    assert whole.headers["accept-ranges"] == "bytes"
    size = len(whole.content)

    part = client.get("/api/projects/ep/audio", headers={"Range": "bytes=0-99"})
    assert part.status_code == 206
    assert len(part.content) == 100
    assert part.headers["content-range"] == f"bytes 0-99/{size}"
    assert part.content == whole.content[:100]

    open_ended = client.get("/api/projects/ep/audio", headers={"Range": "bytes=100-"})
    assert open_ended.status_code == 206
    assert len(open_ended.content) == size - 100

    suffix = client.get("/api/projects/ep/audio", headers={"Range": "bytes=-50"})
    assert suffix.status_code == 206
    assert suffix.content == whole.content[-50:]

    past_end = client.get("/api/projects/ep/audio", headers={"Range": f"bytes={size + 10}-"})
    assert past_end.status_code == 416


def test_preview_renders_just_the_join(client):
    """A preview covers one removal, whichever kind it is, plus context.

    The index is into the removal list, which holds pause trims as well as
    cuts, so every join the export will make can be auditioned.
    """
    import io
    import wave

    body = client.post(
        "/api/projects/ep/cuts", json={"start_word_id": 3, "end_word_id": 5}
    ).json()
    assert len(body["removals"]) > 1, "there should be pause trims as well as the cut"

    for index, removal in enumerate(body["removals"]):
        res = client.get(f"/api/projects/ep/preview/{index}.wav")
        assert res.status_code == 200
        assert res.headers["content-type"].startswith("audio/")
        assert res.content[:4] == b"RIFF"

        with wave.open(io.BytesIO(res.content)) as w:
            seconds = w.getnframes() / w.getframerate()
        # Up to 1.5s of context either side of a removal that is itself gone,
        # clipped at the ends of the file. Never anything like the whole 7s.
        assert 0.3 < seconds <= 3.1, f"removal {index} previewed {seconds:.2f}s"

    assert client.get("/api/projects/ep/preview/99.wav").status_code == 404


def test_preview_leaves_no_temporary_files_behind(client, workspace):
    client.post("/api/projects/ep/cuts", json={"start_word_id": 3, "end_word_id": 5})
    client.get("/api/projects/ep/preview/0.wav")
    assert list((workspace / "ep" / "exports").glob("*")) == []


# ---------------------------------------------------------------- import


def test_import_rejects_things_that_are_not_audio(client, tmp_path):
    junk = tmp_path / "notes.txt"
    junk.write_text("hello")
    res = client.post("/api/projects/import", json={"path": str(junk)})
    assert res.status_code == 400
    assert "audio" in res.json()["error"]

    assert client.post("/api/projects/import", json={"path": str(tmp_path / "ghost.mp3")}).status_code == 400
    assert client.post("/api/projects/import", json={}).status_code == 400


def test_import_refuses_to_overwrite_an_existing_project(client, workspace, tmp_path):
    from podcut.audio import write_wav

    src = tmp_path / "ep.wav"
    write_wav(np.zeros(SR, dtype=np.float32), SR, src)
    assert client.post("/api/projects/import", json={"path": str(src)}).status_code == 409


def test_importing_an_episode_does_not_transcribe_it(client, tmp_path):
    from podcut.audio import write_wav

    src = tmp_path / "second.wav"
    write_wav(np.zeros(SR, dtype=np.float32), SR, src)
    body = client.post("/api/projects/import", json={"path": str(src)}).json()
    assert body["name"] == "second"
    assert body["has_transcript"] is False
    # The page shows a plan for it anyway, so opening it cannot crash.
    assert client.get("/api/projects/second/plan").json()["edited_seconds"] == 0.0


def test_jobs_that_do_not_exist_are_404(client):
    assert client.get("/api/jobs/deadbeef").status_code == 404


def test_the_page_itself_is_served(client):
    html = client.get("/")
    assert html.status_code == 200
    assert "app.js" in html.text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/app.css").status_code == 200


def test_a_missing_envelope_is_rebuilt_rather_than_worked_around(workspace, credentials):
    """Opening a project with no cached envelope rebuilds and caches it.

    The fallback used to be clamp-only cut points, because re-deriving the
    envelope meant decoding the whole episode. It streams now, so there is no
    reason to accept worse joins.
    """
    cache = workspace / "ep" / "envelope.npz"
    cache.unlink()

    with TestClient(create_app(workspace, credentials)) as client:
        assert client.get("/api/projects/ep/plan").status_code == 200
        assert cache.exists()
        assert client.get("/api/projects").json()[0]["has_envelope"] is True


def test_a_corrupt_envelope_does_not_stop_the_window_opening(workspace, credentials):
    cache = workspace / "ep" / "envelope.npz"
    cache.write_bytes(b"not an npz")
    source = Project.open(workspace / "ep").original_path
    source.unlink()  # so the rebuild cannot succeed either

    with TestClient(create_app(workspace, credentials)) as client:
        assert client.get("/api/projects/ep/plan").status_code == 200


# ---------------------------------------------------------------- jobs


def test_transcribing_writes_the_transcript_and_the_envelope(client, workspace, monkeypatch):
    """The transcribe job, with the slow part replaced.

    What is being checked is the plumbing around it: that the job finishes,
    that both files land, and that the already-open session picks them up
    instead of serving the stale "no transcript" state.
    """
    import podcut.transcribe as transcribe_mod

    from podcut.audio import write_wav

    src = workspace.parent / "fresh.wav"
    rng = np.random.default_rng(3)
    write_wav((rng.standard_normal(3 * SR) * 1e-3).astype(np.float32), SR, src)
    client.post("/api/projects/import", json={"path": str(src)})
    assert client.get("/api/projects/fresh/transcript").status_code == 409

    fake = build_transcript(evenly_spaced(4, start=0.3), duration=3.0)
    calls = []

    def stub(audio_path, cfg, progress=None):
        calls.append(audio_path)
        if progress:
            progress(0.5, "halfway")
        return fake

    monkeypatch.setattr(transcribe_mod, "transcribe", stub)

    job = client.post("/api/projects/fresh/transcribe").json()
    assert job["status"] == "running"
    for _ in range(200):
        job = client.get(f"/api/jobs/{job['id']}").json()
        if job["status"] != "running":
            break
        time.sleep(0.02)

    assert job["status"] == "done", job.get("message")
    assert job["result"]["n_words"] == 4
    assert calls, "the job should have called the transcriber"

    project = workspace / "fresh"
    assert project.joinpath("transcript.json").exists()
    assert project.joinpath("envelope.npz").exists()

    # The open session must have been dropped, or the page would still be told
    # there is no transcript.
    body = client.get("/api/projects/fresh/transcript").json()
    assert len(body["words"]) == 4
    assert client.get("/api/projects/fresh/plan").json()["original_seconds"] == pytest.approx(3.0)


def test_a_failing_job_reports_the_reason(client, monkeypatch):
    import podcut.transcribe as transcribe_mod

    def boom(audio_path, cfg, progress=None):
        raise RuntimeError("the model file is missing")

    monkeypatch.setattr(transcribe_mod, "transcribe", boom)
    # Re-transcribing an episode that already has one is allowed; it overwrites.
    job = client.post("/api/projects/ep/transcribe").json()
    for _ in range(200):
        job = client.get(f"/api/jobs/{job['id']}").json()
        if job["status"] != "running":
            break
        time.sleep(0.02)
    assert job["status"] == "error"
    assert "model file is missing" in job["message"]


def test_suggest_without_a_key_points_at_settings(client, monkeypatch):
    monkeypatch.setattr("podcut.server.ant_signed_in", lambda: False)
    res = client.post("/api/projects/ep/suggest", json={"instructions": "cut the intro"})
    assert res.status_code == 400
    assert "Settings" in res.json()["error"]


@pytest.mark.parametrize(
    "exc, expected",
    [
        (RuntimeError("Error code: 401 - {'error': {'type': 'authentication_error'}}"),
         "The AI key was rejected. Check ANTHROPIC_API_KEY and try again."),
        (RuntimeError("Your credit balance is too low"),
         "The Anthropic account is out of credit."),
        (RuntimeError("rate_limit_error"), "The AI is busy right now. Wait a minute and try again."),
        (MemoryError(), "Ran out of memory on this episode. Try a shorter one."),
        (RuntimeError("the model file is missing"), "the model file is missing"),
    ],
)
def test_job_failures_are_explained_in_plain_words(exc, expected):
    """What the page shows must be a sentence, not an API dump."""
    assert friendly_error(exc) == expected


def test_a_failing_job_keeps_the_raw_text_for_debugging(client, monkeypatch):
    import podcut.transcribe as transcribe_mod

    monkeypatch.setattr(
        transcribe_mod, "transcribe",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("invalid x-api-key")),
    )
    job = client.post("/api/projects/ep/transcribe").json()
    for _ in range(200):
        job = client.get(f"/api/jobs/{job['id']}").json()
        if job["status"] != "running":
            break
        time.sleep(0.02)
    assert job["message"] == "The AI key was rejected. Check ANTHROPIC_API_KEY and try again."
    assert job["result"]["detail"] == "invalid x-api-key"


# ---------------------------------------------------------------- settings


def test_settings_never_return_the_key_itself(client):
    """The page is told whether a key exists, and its last four. Never more."""
    client.put("/api/settings/key", json={"key": FAKE_KEY})
    body = client.get("/api/settings").json()
    blob = json.dumps(body)
    assert FAKE_KEY not in blob
    assert body["key_hint"] == FAKE_KEY[-4:]
    assert body["has_key"] is True
    assert body["key_source"] == "file"

    # and not through health either
    assert FAKE_KEY not in json.dumps(client.get("/api/health").json())


def test_saving_a_key_makes_the_ai_pass_reachable(client, monkeypatch):
    """The gate is the key, and saving one opens it. No network either way."""
    import podcut.llm as llm_mod

    monkeypatch.setattr("podcut.server.ant_signed_in", lambda: False)
    assert client.post("/api/projects/ep/suggest", json={}).status_code == 400

    seen = {}

    def stub(transcript, instructions, cfg, progress=None, client=None,
             speaker_names=None, mode="regions"):
        seen["api_key"] = cfg.api_key
        seen["model"] = cfg.model
        seen["names"] = speaker_names
        seen["mode"] = mode
        return llm_mod.LLMResult(cuts=[], rejections=[], chunks=1)

    monkeypatch.setattr(llm_mod, "propose_cuts", stub)

    client.put("/api/settings/key", json={"key": FAKE_KEY})
    job = client.post("/api/projects/ep/suggest", json={}).json()
    assert job["status"] == "running"
    for _ in range(200):
        job = client.get(f"/api/jobs/{job['id']}").json()
        if job["status"] != "running":
            break
        time.sleep(0.02)

    assert job["status"] == "done", job.get("message")
    assert seen["api_key"] == FAKE_KEY, "the saved key must reach the AI pass"
    assert seen["model"] == "claude-sonnet-5-5"
    assert seen["names"] == {}, "the names he gave the voices go with it"


def test_a_malformed_key_is_refused_and_nothing_is_stored(client):
    res = client.put("/api/settings/key", json={"key": "nope"})
    assert res.status_code == 400
    assert "sk-ant-" in res.json()["error"]
    assert client.get("/api/settings").json()["has_key"] is False


def test_removing_the_key(client):
    client.put("/api/settings/key", json={"key": FAKE_KEY})
    body = client.request("DELETE", "/api/settings/key").json()
    assert body["has_key"] is False
    assert body["key_hint"] is None


def test_a_key_from_the_environment_is_not_ours_to_change(workspace, monkeypatch):
    from podcut.credentials import Credentials, FileStore

    creds = Credentials(store=FileStore(workspace / "k"),
                        env={"ANTHROPIC_API_KEY": "sk-ant-from-the-environment-00"})
    with TestClient(create_app(workspace, creds)) as c:
        body = c.get("/api/settings").json()
        assert body["key_source"] == "environment"
        assert body["editable"] is False
        assert c.put("/api/settings/key", json={"key": FAKE_KEY}).status_code == 409
        assert c.request("DELETE", "/api/settings/key").status_code == 409


def test_choosing_a_model_sticks_and_is_what_the_ai_pass_uses(client, workspace):
    assert client.get("/api/settings").json()["model"] == "claude-sonnet-5-5"
    body = client.put("/api/settings", json={"model": "claude-haiku-5-5"}).json()
    assert body["model"] == "claude-haiku-5-5"
    assert (workspace / "settings.json").exists()
    assert client.get("/api/health").json()["llm_model"] == "claude-haiku-5-5"


def test_an_unknown_model_is_refused(client):
    assert client.put("/api/settings", json={"model": "gpt-9"}).status_code == 400
    assert client.get("/api/settings").json()["model"] == "claude-sonnet-5-5"


def test_turning_off_pause_tightening_changes_the_plan_immediately(client):
    before = plan_of(client)
    assert before["n_pauses"] > 0

    client.put("/api/settings", json={"trim_silence": False})
    after = plan_of(client)
    assert after["n_pauses"] == 0
    assert after["pause_seconds"] == 0.0
    assert after["edited_seconds"] > before["edited_seconds"]
    assert after["edited_seconds"] == pytest.approx(after["original_seconds"], abs=0.01)

    client.put("/api/settings", json={"trim_silence": True})
    assert plan_of(client)["n_pauses"] == before["n_pauses"]


def test_the_environment_still_beats_a_saved_preference(client, monkeypatch):
    client.put("/api/settings", json={"model": "claude-haiku-5-5"})
    monkeypatch.setenv("PODCUT_LLM_MODEL", "claude-opus-5-5")
    assert client.get("/api/health").json()["llm_model"] == "claude-opus-5-5"


def test_cost_is_quoted_per_model_for_this_episode(client):
    body = client.get("/api/projects/ep/cost").json()
    assert body["input_tokens"] > 0
    assert body["output_tokens"] > 0
    costs = [m["usd"] for m in body["models"]]
    assert costs == sorted(costs)
    assert all(c < 1.0 for c in costs), "a short episode should cost pennies"


def test_cost_needs_a_transcript(client, tmp_path):
    from podcut.audio import write_wav

    src = tmp_path / "bare.wav"
    write_wav(np.zeros(SR, dtype=np.float32), SR, src)
    client.post("/api/projects/import", json={"path": str(src)})
    assert client.get("/api/projects/bare/cost").status_code == 409


# ---------------------------------------------------------------- waiting


def test_time_left_says_nothing_until_it_knows():
    from podcut.server import time_left

    assert time_left(1.0, 0.0) is None
    assert time_left(1.0, 0.01) is None      # too early to extrapolate
    assert time_left(100.0, 1.0) is None     # finished


def test_time_left_reads_like_a_sentence():
    from podcut.server import time_left

    # a tenth done after two minutes: eighteen to go
    assert time_left(120.0, 0.1) == "about 18 minutes left"
    assert time_left(60.0, 0.5) == "under a minute left"
    assert time_left(100.0, 0.5) == "about 2 minutes left"
    assert time_left(55.0, 0.33) == "about 2 minutes left"


# ---------------------------------------------------------------- speakers
#
# The transcript is immutable once written, so the names he gives the voices
# live beside it and are applied for display. These tests are mostly about
# that separation holding.


@pytest.fixture
def labelled(workspace):
    """The project's transcript, with two voices on it."""
    from podcut.diarize import Turn, label

    from dataclasses import replace

    project = Project.open(workspace / "ep")
    transcript = project.load_transcript()
    # A full stop before the handover, as speech has: labels settle a sentence
    # at a time, so an unpunctuated run of ten words goes to one voice.
    transcript = replace(
        transcript,
        words=tuple(
            replace(w, text=w.text + ".") if w.id == 6 else w
            for w in transcript.words
        ),
    )
    # Words run 1.0s to about 5.9s; hand over in the middle.
    turns = [Turn(0.0, 4.0, 0), Turn(4.0, 7.0, 1)]
    label(transcript, turns).save(project.transcript_path)
    return project


def test_the_voices_are_listed_most_talkative_first(client, labelled):
    body = client.get("/api/projects/ep/speakers").json()
    rows = body["speakers"]
    assert [r["label"] for r in rows] == ["Speaker 1", "Speaker 2"]
    assert rows[0]["seconds"] >= rows[1]["seconds"]
    assert [r["named"] for r in rows] == [False, False]
    assert rows[0]["position"] == "1"


def test_naming_a_voice_shows_up_in_the_transcript(client, labelled):
    client.put("/api/projects/ep/speakers", json={"names": {"1": "Dave"}})
    body = client.get("/api/projects/ep/transcript").json()
    assert body["speaker_names"] == {"Speaker 1": "Dave"}
    # The words themselves still say Speaker 1: renaming rewrites nothing.
    assert {w["speaker"] for w in body["words"]} == {"Speaker 1", "Speaker 2"}


def test_naming_one_voice_leaves_the_other_alone(client, labelled):
    client.put("/api/projects/ep/speakers", json={"names": {"1": "Dave"}})
    body = client.put(
        "/api/projects/ep/speakers", json={"names": {"2": "Rivka"}}
    ).json()
    assert body["names"] == {"Speaker 1": "Dave", "Speaker 2": "Rivka"}


def test_an_empty_name_puts_the_label_back(client, labelled):
    client.put("/api/projects/ep/speakers", json={"names": {"1": "Dave"}})
    body = client.put("/api/projects/ep/speakers", json={"names": {"1": ""}}).json()
    assert body["names"] == {}
    assert [r["named"] for r in body["speakers"]] == [False, False]


def test_a_very_long_name_is_cut_short_rather_than_refused(client, labelled):
    body = client.put(
        "/api/projects/ep/speakers", json={"names": {"1": "D" * 200}}
    ).json()
    assert body["names"] == {"Speaker 1": "D" * 40}


def test_speaker_keys_are_positions_not_labels(client, labelled):
    res = client.put("/api/projects/ep/speakers", json={"names": {"Speaker 1": "D"}})
    assert res.status_code == 400
    assert "positions" in res.json()["error"]
    assert client.put("/api/projects/ep/speakers", json={}).status_code == 400


def test_renaming_does_not_touch_the_transcript_file(client, labelled):
    before = labelled.transcript_path.read_bytes()
    client.put("/api/projects/ep/speakers", json={"names": {"1": "Dave"}})
    assert labelled.transcript_path.read_bytes() == before


def test_speakers_are_empty_but_answerable_before_transcription(client, workspace):
    Project.open(workspace / "ep").transcript_path.unlink()
    with TestClient(create_app(workspace, Credentials(store=None, env={}))) as c:
        body = c.get("/api/projects/ep/speakers").json()
        assert body["speakers"] == [] and body["names"] == {}


def test_the_file_picker_offers_exactly_what_import_accepts():
    """These three used to be three lists; dragging in a .mov worked while
    the Open dialog greyed it out."""
    from podcut.audio import AUDIO_SUFFIXES

    with TestClient(create_app(Path("."), Credentials(store=None, env={}))) as c:
        offered = c.get("/api/health").json()["audio_suffixes"]
    assert set(offered) == set(AUDIO_SUFFIXES)

    pytest.importorskip("webview")
    from podcut.app import AUDIO_PATTERN

    assert set(AUDIO_PATTERN.split(";")) == {f"*{s}" for s in AUDIO_SUFFIXES}


def test_the_filler_group_is_switched_from_one_request(client, workspace):
    """He decides about the group, not about 186 separate words."""
    from podcut.edl import Cut
    from podcut.project import Project

    project = Project.open(workspace / "ep")
    edl = project.load_edl()
    edl.cuts = [
        Cut.new(2, 2, "ai", "filler", "um"),
        Cut.new(4, 4, "ai", "retake", "the the"),
        Cut.new(7, 8, "user", "other", "mine"),
    ]
    project.save_edl(edl)

    out = client.post("/api/projects/ep/cuts/tidy", json={"enabled": False}).json()
    assert out["n_tidy"] == 2
    by = {c["reason"]: c for c in out["cuts"]}
    assert by["filler"]["enabled"] is False
    assert by["retake"]["enabled"] is False
    assert by["other"]["enabled"] is True, "his own cut is not the AI's to switch"

    back = client.post("/api/projects/ep/cuts/tidy", json={"enabled": True}).json()
    assert all(c["enabled"] for c in back["cuts"])


def test_an_unknown_pass_is_refused(client, workspace, monkeypatch):
    monkeypatch.setattr("podcut.server.ant_signed_in", lambda: True)
    r = client.post("/api/projects/ep/suggest", json={"mode": "guesswork"})
    assert r.status_code == 400


def test_a_suggested_passage_changes_nothing_until_it_is_accepted(client, workspace):
    """The whole point of the pass: it marks, it does not cut."""
    from podcut.edl import Cut
    from podcut.project import Project

    project = Project.open(workspace / "ep")
    edl = project.load_edl()
    edl.cuts = [Cut.new(3, 6, "ai", "tangent", "a tangent about tickets",
                        enabled=False, proposed=True)]
    project.save_edl(edl)

    out = client.get("/api/projects/ep/plan").json()
    assert out["n_proposed"] == 1
    assert out["cuts"][0]["proposed"] is True
    # It carries what he needs to judge it without playing the whole file.
    assert out["cuts"][0]["text"]
    a = out["cuts"][0]["start_seconds"]
    b = out["cuts"][0]["end_seconds"]
    assert b > a
    # Nothing is taken out of the passage it is pointing at.
    assert not [r for r in out["removals"] if r["start"] < b and r["end"] > a]

    cut_id = out["cuts"][0]["id"]
    after = client.post(f"/api/projects/ep/cuts/{cut_id}/enabled",
                        json={"enabled": True}).json()
    assert after["n_proposed"] == 0
    assert after["edited_seconds"] < out["edited_seconds"], "now it cuts"

    # And one undo puts the question back, unanswered.
    back = client.post("/api/projects/ep/undo").json()
    assert back["n_proposed"] == 1
    assert back["edited_seconds"] == out["edited_seconds"]


def test_turning_a_suggestion_down_stops_it_asking(client, workspace):
    from podcut.edl import Cut
    from podcut.project import Project

    project = Project.open(workspace / "ep")
    edl = project.load_edl()
    edl.cuts = [Cut.new(3, 6, "ai", "tangent", "x", enabled=False, proposed=True)]
    project.save_edl(edl)

    cut_id = client.get("/api/projects/ep/plan").json()["cuts"][0]["id"]
    out = client.post(f"/api/projects/ep/cuts/{cut_id}/enabled",
                      json={"enabled": False}).json()
    assert out["n_proposed"] == 0
    assert out["cuts"][0]["enabled"] is False
    assert out["cuts"][0]["proposed"] is False


# ---------------------------------------------------------------------------
# adjusting a cut's edges, renaming and deleting an episode


def test_the_trim_panel_gets_what_it_needs_to_draw(client, workspace):
    from podcut.edl import Cut
    from podcut.project import Project

    project = Project.open(workspace / "ep")
    edl = project.load_edl()
    edl.cuts = [Cut.new(3, 5, "user", "other", "mine")]
    project.save_edl(edl)
    cut_id = client.get("/api/projects/ep/plan").json()["cuts"][0]["id"]

    d = client.get(f"/api/projects/ep/cuts/{cut_id}/edges").json()
    assert d["by_hand"] is False
    # The window reaches past the cut on both sides, which is what makes it
    # possible to drag an edge into the neighbouring word.
    assert d["window"]["start"] < d["automatic"]["start"]
    assert d["window"]["end"] > d["automatic"]["end"]
    assert d["now"] == d["automatic"]
    # And the words either side, marked for which are going.
    assert any(w["cut"] for w in d["words"])
    assert any(not w["cut"] for w in d["words"])


def test_moving_an_edge_moves_the_audio_and_can_be_undone(client, workspace):
    from podcut.edl import Cut
    from podcut.project import Project

    project = Project.open(workspace / "ep")
    edl = project.load_edl()
    edl.cuts = [Cut.new(3, 5, "user", "other", "mine")]
    project.save_edl(edl)

    before = client.get("/api/projects/ep/plan").json()
    cut_id = before["cuts"][0]["id"]
    auto = client.get(f"/api/projects/ep/cuts/{cut_id}/edges").json()["automatic"]

    out = client.post(f"/api/projects/ep/cuts/{cut_id}/edges",
                      json={"start": auto["start"], "end": auto["end"] + 0.2}).json()
    assert out["cuts"][0]["end_at"] == pytest.approx(auto["end"] + 0.2)
    assert out["edited_seconds"] < before["edited_seconds"], "it removes more now"

    back = client.post("/api/projects/ep/undo").json()
    assert back["cuts"][0]["end_at"] is None
    assert back["edited_seconds"] == pytest.approx(before["edited_seconds"])


def test_handing_the_edges_back_to_the_maths(client, workspace):
    from podcut.edl import Cut
    from podcut.project import Project

    project = Project.open(workspace / "ep")
    edl = project.load_edl()
    edl.cuts = [Cut.new(3, 5, "user", "other", "mine", start_at=1.0, end_at=1.5)]
    project.save_edl(edl)
    cut_id = client.get("/api/projects/ep/plan").json()["cuts"][0]["id"]

    out = client.post(f"/api/projects/ep/cuts/{cut_id}/edges", json={"reset": True}).json()
    assert out["cuts"][0]["start_at"] is None
    assert out["cuts"][0]["end_at"] is None


def test_a_backwards_or_out_of_range_edge_is_refused(client, workspace):
    from podcut.edl import Cut
    from podcut.project import Project

    project = Project.open(workspace / "ep")
    edl = project.load_edl()
    edl.cuts = [Cut.new(3, 5, "user", "other", "mine")]
    project.save_edl(edl)
    cut_id = client.get("/api/projects/ep/plan").json()["cuts"][0]["id"]
    url = f"/api/projects/ep/cuts/{cut_id}/edges"

    assert client.post(url, json={"start": 2.0, "end": 1.0}).status_code == 400
    assert client.post(url, json={"start": 0.0, "end": 9e9}).status_code == 400
    assert client.post(url, json={"start": "soon", "end": 2.0}).status_code == 400


def test_renaming_an_episode_moves_its_folder(client, workspace):
    out = client.post("/api/projects/ep/rename", json={"name": "Shabbos special"}).json()
    assert out["name"] == "Shabbos special"
    assert (workspace / "Shabbos special" / "project.json").exists()
    assert not (workspace / "ep").exists()
    assert "Shabbos special" in [p["name"] for p in client.get("/api/projects").json()]


def test_a_rename_cannot_escape_the_episodes_folder(client, workspace):
    """The name becomes a directory name, so this is the one that matters.

    A name with a slash in it is not refused, it is defanged -- the slash
    becomes an underscore, the same as every other character a folder name
    should not carry. What must never happen is a folder outside the episodes
    folder, whatever he types.
    """
    before = sorted(p.name for p in workspace.parent.iterdir())

    for bad in ("..", "   ", "", "a/../../b"):
        assert client.post("/api/projects/ep/rename",
                           json={"name": bad}).status_code == 400, bad
    assert (workspace / "ep" / "project.json").exists()

    out = client.post("/api/projects/ep/rename", json={"name": "../escaped"}).json()
    assert out["name"] == "_escaped", "defanged, and he is told the name he got"
    assert (workspace / "_escaped" / "project.json").exists()
    assert sorted(p.name for p in workspace.parent.iterdir()) == before


def test_a_rename_says_which_name_it_actually_used(client, workspace):
    """An apostrophe cannot go in the folder name, so it becomes an
    underscore -- and the answer carries the real name, so the page can say
    so rather than quietly showing something he did not type."""
    out = client.post("/api/projects/ep/rename", json={"name": "Dad's episode"}).json()
    assert out["name"] == "Dad_s episode"


def test_a_rename_onto_an_existing_episode_is_refused(client, workspace):
    (workspace / "other").mkdir()
    (workspace / "other" / "project.json").write_text("{}")
    assert client.post("/api/projects/ep/rename", json={"name": "other"}).status_code == 409
    assert (workspace / "ep" / "project.json").exists()


def test_deleting_an_episode_keeps_the_recording(client, workspace):
    """The app's one promise is that it never destroys a recording."""
    out = client.delete("/api/projects/ep").json()
    assert out["deleted"] == "ep"
    assert not (workspace / "ep").exists()
    assert client.get("/api/projects").json() == []

    kept = list((workspace / ".deleted").glob("ep-*"))
    assert len(kept) == 1
    assert (kept[0] / "project.json").exists()


def test_deleting_an_episode_that_is_not_there(client):
    assert client.delete("/api/projects/nope").status_code == 404


# ---------------------------------------------------------------------------
# how many people are talking
#
# Worked out automatically, this was wrong in both directions on real
# material: three voices in a two-person interview, one voice in a two-person
# clip. The count now comes in with the request instead.


def transcribe_with_spy(monkeypatch):
    """Capture the diarize config transcription is actually handed."""
    from podcut import transcribe as tmod
    from tests.conftest import build_transcript, evenly_spaced

    seen = {}

    def fake(audio_path, whisper, diarize_cfg, progress=None):
        seen["n_speakers"] = diarize_cfg.n_speakers
        if progress:
            progress(1.0, "done")
        return build_transcript(evenly_spaced(6)), None

    monkeypatch.setattr(tmod, "_WORKER", staticmethod(fake), raising=False)
    tmod.set_worker(fake)
    return seen


def test_the_speaker_count_reaches_the_diarizer(client, workspace, monkeypatch):
    from podcut import transcribe as tmod

    seen = transcribe_with_spy(monkeypatch)
    try:
        job = client.post("/api/projects/ep/transcribe", json={"n_speakers": 2}).json()
        assert job["status"] in ("running", "done", "queued")
        for _ in range(200):
            j = client.get(f"/api/jobs/{job['id']}").json()
            if j["status"] in ("done", "error"):
                break
            time.sleep(0.02)
        assert seen["n_speakers"] == 2
    finally:
        tmod.set_worker(None)


def test_asking_for_no_number_still_means_work_it_out(client, monkeypatch):
    """0 is the old behaviour, still reachable for anyone who wants it."""
    from podcut import transcribe as tmod

    seen = transcribe_with_spy(monkeypatch)
    try:
        job = client.post("/api/projects/ep/transcribe", json={}).json()
        for _ in range(200):
            j = client.get(f"/api/jobs/{job['id']}").json()
            if j["status"] in ("done", "error"):
                break
            time.sleep(0.02)
        assert seen["n_speakers"] == 0
    finally:
        tmod.set_worker(None)


def test_a_nonsense_speaker_count_is_refused_before_anything_runs(client):
    for bad in ({"n_speakers": "two"}, {"n_speakers": 11}, {"n_speakers": -1},
                {"n_speakers": True}, {"n_speakers": [2]}):
        res = client.post("/api/projects/ep/transcribe", json=bad)
        assert res.status_code == 400, bad
    # And the same answer through the relabel route, which shares the check.
    assert client.post("/api/projects/ep/relabel",
                       json={"n_speakers": 11}).status_code == 400


# ---------------------------------------------------------------------------
# the timeline: cutting by time, and putting audio into the episode


def a_jingle(tmp_path, name="jingle.wav", seconds=3.0):
    from podcut.audio import write_wav

    tone = (np.sin(2 * np.pi * 880 * np.arange(int(SR * seconds)) / SR) * 0.3)
    path = tmp_path / name
    write_wav(tone.astype(np.float32), SR, path)
    return path


def test_cutting_a_span_of_time_removes_exactly_that_span(client, workspace):
    before = client.get("/api/projects/ep/plan").json()
    out = client.post("/api/projects/ep/cuts/time",
                      json={"start": 0.30, "end": 0.70}).json()
    assert out["edited_seconds"] < before["edited_seconds"]

    # It is an ordinary cut underneath, with the times he drew kept exactly.
    mine = [c for c in out["cuts"] if c["source"] == "user"]
    assert len(mine) == 1
    assert mine[0]["start_at"] == pytest.approx(0.30)
    assert mine[0]["end_at"] == pytest.approx(0.70)
    # A removal begins exactly where he started drawing and covers all of
    # what he drew. It may run PAST it, because the silence on the far side
    # was already being tightened and the two spans touch, so they merge --
    # the union of "what he asked for" and "what was going anyway".
    covering = [r for r in out["removals"]
                if r["start"] <= 0.30 + 1e-6 and r["end"] >= 0.70 - 1e-6]
    assert covering, out["removals"]
    assert covering[0]["start"] == pytest.approx(0.30)


def test_a_time_cut_can_be_undone_like_any_other(client):
    before = client.get("/api/projects/ep/plan").json()["edited_seconds"]
    client.post("/api/projects/ep/cuts/time", json={"start": 0.3, "end": 0.7})
    after = client.post("/api/projects/ep/undo").json()
    assert after["edited_seconds"] == pytest.approx(before)


def test_a_backwards_or_empty_time_cut_is_refused(client):
    assert client.post("/api/projects/ep/cuts/time",
                       json={"start": 0.5, "end": 0.5}).status_code == 400
    assert client.post("/api/projects/ep/cuts/time",
                       json={"start": "soon", "end": 1.0}).status_code == 400
    assert client.post("/api/projects/ep/cuts/time", json={}).status_code == 400


def test_audio_can_be_put_into_the_episode(client, workspace, tmp_path):
    src = a_jingle(tmp_path)
    media = client.post("/api/projects/ep/media", json={"path": str(src)}).json()
    assert media["file"].endswith(".wav")
    assert media["duration"] == pytest.approx(3.0, abs=0.1)

    plan = client.get("/api/projects/ep/plan").json()
    out = client.post("/api/projects/ep/inserts",
                      json={"file": media["file"], "before_word_id": 4,
                            "label": "Ad break"}).json()
    assert len(out["inserts"]) == 1
    assert out["inserts"][0]["label"] == "Ad break"
    # The episode is longer by what was added, and the cuts are untouched.
    assert out["added_seconds"] == pytest.approx(3.0, abs=0.1)
    assert out["final_seconds"] == pytest.approx(out["edited_seconds"] + out["added_seconds"])
    assert out["edited_seconds"] == pytest.approx(plan["edited_seconds"])

    # And it shows up on the timeline, between the episode's own clips.
    tline = client.get("/api/projects/ep/timeline").json()
    kinds = [c["kind"] for c in tline["clips"]]
    assert "insert" in kinds
    assert kinds[0] == "episode" and kinds[-1] == "episode"


def test_the_added_file_is_copied_in_and_made_read_only(client, workspace, tmp_path):
    """The episode's folder is the whole episode, and nothing writes to a
    recording -- an added one included."""
    src = a_jingle(tmp_path)
    got = client.post("/api/projects/ep/media", json={"path": str(src)}).json()
    copied = workspace / "ep" / "media" / got["file"]
    assert copied.is_file()
    assert copied.stat().st_mode & 0o222 == 0, "should not be writable"
    # Deleting the original it was copied from changes nothing.
    src.unlink()
    assert client.get("/api/projects/ep/timeline").status_code == 200


def test_added_audio_can_be_moved_trimmed_renamed_and_taken_out(client, tmp_path):
    src = a_jingle(tmp_path)
    media = client.post("/api/projects/ep/media", json={"path": str(src)}).json()
    out = client.post("/api/projects/ep/inserts",
                      json={"file": media["file"], "before_word_id": 4}).json()
    ins = out["inserts"][0]["id"]

    moved = client.post(f"/api/projects/ep/inserts/{ins}",
                        json={"before_word_id": 7}).json()
    assert moved["inserts"][0]["before_word_id"] == 7

    trimmed = client.post(f"/api/projects/ep/inserts/{ins}",
                          json={"start_at": 0.5, "end_at": 2.0}).json()
    assert trimmed["added_seconds"] == pytest.approx(1.5, abs=0.01)

    named = client.post(f"/api/projects/ep/inserts/{ins}",
                        json={"label": "Sponsor"}).json()
    assert named["inserts"][0]["label"] == "Sponsor"

    quiet = client.post(f"/api/projects/ep/inserts/{ins}",
                        json={"gain_db": -6}).json()
    assert quiet["inserts"][0]["gain_db"] == pytest.approx(-6)

    gone = client.delete(f"/api/projects/ep/inserts/{ins}").json()
    assert gone["inserts"] == []
    assert gone["added_seconds"] == 0.0


def test_nonsense_changes_to_added_audio_are_refused(client, tmp_path):
    src = a_jingle(tmp_path)
    media = client.post("/api/projects/ep/media", json={"path": str(src)}).json()
    out = client.post("/api/projects/ep/inserts",
                      json={"file": media["file"], "before_word_id": 4}).json()
    ins = out["inserts"][0]["id"]
    url = f"/api/projects/ep/inserts/{ins}"

    assert client.post(url, json={"start_at": 2.0, "end_at": 1.0}).status_code == 400
    assert client.post(url, json={"end_at": 99.0}).status_code == 400
    assert client.post(url, json={"gain_db": 40}).status_code == 400
    assert client.post(url, json={"before_word_id": 9999}).status_code == 400
    assert client.post(url, json={}).status_code == 400
    assert client.post("/api/projects/ep/inserts/nope", json={"label": "x"}).status_code == 404


def test_audio_that_is_not_in_the_episodes_media_folder_is_refused(client):
    """The file name comes off the wire, so it is checked by where it lands."""
    for bad in ("../../etc/passwd", "../original.wav", "/etc/passwd"):
        res = client.post("/api/projects/ep/inserts",
                          json={"file": bad, "before_word_id": 4})
        assert res.status_code == 404, bad
        assert client.get(f"/api/projects/ep/media/{bad}").status_code in (404, 400)


def test_a_file_that_is_not_audio_is_refused(client, tmp_path):
    note = tmp_path / "notes.txt"
    note.write_text("not audio")
    assert client.post("/api/projects/ep/media",
                       json={"path": str(note)}).status_code == 400
    assert client.post("/api/projects/ep/media",
                       json={"path": str(tmp_path / "nope.wav")}).status_code == 404


def test_the_waveform_can_be_asked_for_any_span(client):
    w = client.get("/api/projects/ep/waveform?start=0&end=1&n=50").json()
    assert len(w["levels"]) == 50
    assert all(0.0 <= v <= 1.0 for v in w["levels"])
    assert w["duration"] > 0
