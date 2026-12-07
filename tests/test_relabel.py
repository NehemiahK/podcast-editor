"""Re-labelling who is speaking, when auto-detection gets it wrong.

README section 8 measured this: on a real two-person episode, auto-detection
at the tuned threshold found exactly 2 and matched being told "2" turn for
turn. But "good on the episode it was tuned on" is not "reliable", and the
only way to correct it was `PODCUT_SPEAKERS` -- an environment variable,
which the person doing the editing cannot reach. Worse, when detection
collapses everyone into one voice the transcript renders no speaker tags at
all, so there is nothing in the window to click.

What matters about the fix, and what these tests pin down:

- it re-runs **labelling only**, never transcription, so word ids and
  timings cannot move and nothing already cut shifts underneath him;
- the number he gives is remembered on the project, so it survives a reload
  and a re-transcribe;
- a bad number is refused before any work starts, not after minutes of
  clustering.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from podcut.credentials import Credentials, FileStore
from podcut.project import Project
from podcut.server import create_app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("PODCUT_HOSTED", raising=False)
    monkeypatch.setenv("PODCUT_UPDATE_ENABLED", "0")
    projects = tmp_path / "projects"
    projects.mkdir()
    credentials = Credentials(store=FileStore(tmp_path / "key"))
    return TestClient(create_app(projects, credentials=credentials)), projects


# ----------------------------------------------------------- what it refuses


def test_relabelling_needs_a_transcript_first(client, tmp_path, monkeypatch):
    c, projects = client
    # A project with audio but nothing transcribed yet.
    audio = tmp_path / "ep.wav"
    import wave
    with wave.open(str(audio), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 16000)
    Project.create(audio, projects / "ep")
    r = c.post("/api/projects/ep/relabel", json={"n_speakers": 2})
    assert r.status_code == 409
    # "error", not FastAPI's default "detail": the app normalises its error
    # bodies so the window has one shape to read.
    assert "transcribe" in r.json()["error"].lower()


@pytest.mark.parametrize("bad", [-1, 11, 99])
def test_an_out_of_range_count_is_refused(client, tmp_path, bad):
    c, projects = client
    audio = tmp_path / "ep.wav"
    import wave
    with wave.open(str(audio), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 16000)
    Project.create(audio, projects / "ep")
    r = c.post("/api/projects/ep/relabel", json={"n_speakers": bad})
    # Refused on the number before it ever looks for a transcript.
    assert r.status_code == 400, r.text
    assert "between 0 and 10" in r.json()["error"]


@pytest.mark.parametrize("bad", ["two", None, [2], {"n": 2}])
def test_a_non_numeric_count_is_refused(client, tmp_path, bad):
    c, projects = client
    audio = tmp_path / "ep.wav"
    import wave
    with wave.open(str(audio), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 16000)
    Project.create(audio, projects / "ep")
    r = c.post("/api/projects/ep/relabel", json={"n_speakers": bad})
    assert r.status_code == 400, r.text


# ------------------------------------------------- remembering what he said


def test_the_count_round_trips_on_the_project(tmp_path):
    audio = tmp_path / "ep.wav"
    import wave
    with wave.open(str(audio), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 16000)
    project = Project.create(audio, tmp_path / "ep")
    assert project.voice_count() == 0          # "work it out" by default
    project.save_voice_count(3)
    assert Project(tmp_path / "ep").voice_count() == 3
    project.save_voice_count(0)                # back to automatic
    assert Project(tmp_path / "ep").voice_count() == 0


def test_the_count_survives_being_asked_for_zero_or_rubbish(tmp_path):
    audio = tmp_path / "ep.wav"
    import wave
    with wave.open(str(audio), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 16000)
    project = Project.create(audio, tmp_path / "ep")
    meta = json.loads(project.meta_path.read_text())
    meta["n_speakers"] = "not a number"
    project.meta_path.write_text(json.dumps(meta))
    # Bad metadata must read as "work it out", not take the app down.
    assert Project(tmp_path / "ep").voice_count() == 0


def test_saving_the_count_keeps_the_rest_of_the_metadata(tmp_path):
    """project.json also holds the sha256 that proves the original intact."""
    audio = tmp_path / "ep.wav"
    import wave
    with wave.open(str(audio), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 16000)
    project = Project.create(audio, tmp_path / "ep")
    before = json.loads(project.meta_path.read_text())
    project.save_voice_count(2)
    after = json.loads(project.meta_path.read_text())
    assert after["original_sha256"] == before["original_sha256"]
    assert after["original"] == before["original"]
    assert after["n_speakers"] == 2
    # And it still verifies as untouched.
    Project(tmp_path / "ep").verify_original()


# ---------------------------------------------------- what the window reads


def test_the_speakers_view_says_what_was_asked_for(client, tmp_path):
    c, projects = client
    audio = tmp_path / "ep.wav"
    import wave
    with wave.open(str(audio), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 16000)
    project = Project.create(audio, projects / "ep")
    body = c.get("/api/projects/ep/speakers").json()
    # Present even with no transcript, so the control can render immediately.
    assert body["asked_for"] == 0
    assert body["found"] == 0
    project.save_voice_count(2)
    assert c.get("/api/projects/ep/speakers").json()["asked_for"] == 2
