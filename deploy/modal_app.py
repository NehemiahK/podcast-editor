"""Run the editor on Modal, so he can open a URL instead of installing it.

    modal deploy deploy/modal_app.py

The shape, and why it is this shape
-----------------------------------
Two containers, not one:

  * **web** -- CPU, cheap, holds the FastAPI app he actually talks to. It
    serves the page, streams audio while he edits, plans cuts and renders
    the export. None of that wants a GPU, and this container is alive for as
    long as he has the tab open.
  * **import_episode** -- GPU, alive for the two or three minutes an episode
    takes to transcribe, then gone.

Putting both in one GPU container would be simpler and would bill a GPU for
every minute he spends reading a transcript. The split is the whole reason
this costs cents.

They share a Volume, so the 65 MB episode is written once by the web
container and read in place by the GPU one. Nothing large crosses the wire
between them.

This is the only file in the project that knows Modal exists. The app itself
takes a worker through `podcut.transcribe.set_worker`, so moving to another
host means rewriting this file and nothing else.

What to run first
-----------------
`scripts/set_passphrase.py` prints the hash and the exact
`modal secret create` line to paste. README section 8c has the whole
sequence, in order.
"""

from __future__ import annotations

import os
from pathlib import Path

import modal

APP_NAME = "podcast-editor"

#: Where his episodes live, and the one thing here that must outlive a
#: container. Volumes are not billed as egress, which is why the audio is
#: read from here rather than passed between functions.
volume = modal.Volume.from_name(f"{APP_NAME}-data", create_if_missing=True)
DATA = Path("/data")
PROJECTS = DATA / "projects"

#: The models, cached so only the first import of all time pays 1.5 GB.
models = modal.Volume.from_name(f"{APP_NAME}-models", create_if_missing=True)
MODELS = Path("/models")

#: PODCUT_PASSPHRASE_HASH, and optionally ANTHROPIC_API_KEY. Created once
#: with `modal secret create`; never in this file and never in the repo.
secrets = [modal.Secret.from_name(APP_NAME)]

ROOT = Path(__file__).resolve().parent.parent

#: Built from the same requirements.lock the Mac install uses, so the hosted
#: copy and his copy run identical versions of everything.
#:
#: That file carries `sys_platform == 'darwin'` markers on pywebview and the
#: pyobjc packages, and it has to keep them. They are the Mac window's
#: dependencies, which this container has no use for -- but pyobjc-core does
#: not merely go unused on Linux, it refuses to *build*, and takes the whole
#: image down with it. tests/test_requirements_lock.py holds that line, so a
#: lock regenerated on a Mac fails in a second rather than six minutes into
#: a remote build.
image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("ffmpeg")
    .pip_install_from_requirements(str(ROOT / "requirements.lock"))
    .add_local_dir(str(ROOT / "podcut"), remote_path="/app/podcut")
    .add_local_file(str(ROOT / "pyproject.toml"), remote_path="/app/pyproject.toml")
)

app = modal.App(APP_NAME)

COMMON_ENV = {
    "PYTHONPATH": "/app",
    "PODCUT_HOSTED": "1",
    "PODCUT_PROJECTS": str(PROJECTS),
    # Keep the weights on the models volume rather than in the container,
    # which is what makes a cold GPU start seconds instead of minutes.
    "XDG_CACHE_HOME": str(MODELS),
    "HF_HOME": str(MODELS / "huggingface"),
    "PODCUT_DIARIZE_MODELS": str(MODELS / "diarization"),
    # Updating is a redeploy here, so the in-app updater has nothing to do.
    "PODCUT_UPDATE_ENABLED": "0",
}


# --------------------------------------------------------------- the GPU bit


@app.function(
    image=image,
    gpu="L4",
    volumes={DATA: volume, MODELS: models},
    secrets=secrets,
    timeout=60 * 60,
    # One episode at a time is all one person needs, and it keeps a stuck
    # job from quietly starting a second GPU.
    max_containers=2,
)
def import_episode(project_name: str, audio_path: str) -> dict:
    """Transcribe and label one episode. Runs on a GPU, briefly.

    Takes a path rather than bytes: both containers see the same Volume, so
    sending the audio would be paying to move a file that is already there.

    Progress goes into a Modal Dict under the project's name, because the
    web container cannot see into this one and he should not watch a bar
    that does not move for three minutes.
    """
    import sys

    sys.path.insert(0, "/app")
    from podcut.config import Settings
    from podcut.transcribe import transcribe_and_label

    volume.reload()                       # see what the web container wrote
    settings = Settings.from_env()
    progress_board = modal.Dict.from_name(f"{APP_NAME}-progress", create_if_missing=True)

    def report(fraction: float, message: str) -> None:
        progress_board[project_name] = {"progress": float(fraction), "message": message}

    transcript, note = transcribe_and_label(
        audio_path, settings.whisper, settings.diarize, report
    )
    return {"transcript": transcript.to_dict(), "note": note}


# --------------------------------------------------------------- the web bit


@app.function(
    image=image,
    volumes={DATA: volume, MODELS: models},
    secrets=secrets,
    # He reads a transcript for a long time between clicks; scaling to zero
    # under him would lose the uvicorn-side job state mid-import.
    scaledown_window=20 * 60,
    max_containers=1,
    timeout=60 * 60,
)
@modal.concurrent(max_inputs=20)
@modal.asgi_app()
def web():
    """The same FastAPI app his Mac runs, with imports sent to the GPU."""
    import sys

    sys.path.insert(0, "/app")
    from podcut.server import create_app
    from podcut.transcribe import set_worker
    from podcut.transcript import Transcript

    PROJECTS.mkdir(parents=True, exist_ok=True)

    def on_gpu(audio_path, whisper, diarize_cfg, progress=None):
        """Hand the import to the GPU container and follow along.

        Returns exactly what the local path returns, so nothing upstream
        knows the difference.
        """
        import time

        name = Path(audio_path).parent.name
        board = modal.Dict.from_name(f"{APP_NAME}-progress", create_if_missing=True)
        board[name] = {"progress": 0.0, "message": "starting the transcriber"}

        call = import_episode.spawn(name, str(audio_path))
        while True:
            try:
                result = call.get(timeout=2)
                break
            except TimeoutError:
                if progress:
                    state = board.get(name) or {}
                    progress(
                        float(state.get("progress", 0.0)),
                        str(state.get("message", "working on the GPU")),
                    )
                time.sleep(0.5)

        board.pop(name, None)
        volume.reload()
        return Transcript.from_dict(result["transcript"]), result["note"]

    set_worker(on_gpu)

    class SharedAttempts:
        """The failed-sign-in count, kept where every container can see it.

        Held in memory it would be worthless here: Modal starts more web
        containers under load, each with a count of zero, so an attacker
        guessing hard would be handed a fresh budget every time one spun up.
        A Dict is the same mechanism the import progress already uses.
        """

        KEY = "signin"

        def _board(self):
            return modal.Dict.from_name(f"{APP_NAME}-attempts", create_if_missing=True)

        def read(self):
            state = self._board().get(self.KEY) or {}
            return int(state.get("failures", 0)), float(state.get("locked_until", 0.0))

        def write(self, failures, locked_until):
            self._board()[self.KEY] = {
                "failures": int(failures),
                "locked_until": float(locked_until),
            }

    application = create_app(PROJECTS, attempt_counter=SharedAttempts())

    # Everything the app writes -- the project, the transcript, the edits,
    # the export -- has to be committed or the next container will not see
    # it. Doing it per-response is the blunt version and costs little.
    @application.middleware("http")
    async def persist(request, call_next):
        response = await call_next(request)
        if request.method in ("POST", "PUT", "DELETE"):
            volume.commit()
        return response

    return application
