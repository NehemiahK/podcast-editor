"""Local HTTP API behind the Mac app window.

Bound to 127.0.0.1 only. There are no accounts and no auth because there is
exactly one user on one machine; the window is the only client.

The rule from the PRD holds here: this layer adds no editing logic. It toggles
`enabled` on cuts, adds `source: "user"` cuts, and calls plan_removals/render.
Every decision about what an edit means lives in podcut/cutpoints.py and
podcut/history.py, where it is tested.
"""

from __future__ import annotations

import os
import re
import shutil
import threading
import time
import traceback
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np
from fastapi import FastAPI, HTTPException, Request, UploadFile, File
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles

from . import __version__
from .audio import decode_window, probe, require_ffmpeg, write_wav
from .auth import SESSION_COOKIE, SESSION_SECONDS, Attempts, Auth, check_passphrase
from .credentials import Credentials
from .config import Settings
from .cutpoints import Interval, edited_duration, plan_removals, removal_breakdown
from .edl import EDL
from .diarize import display_label
from .envelope import Envelope
from .history import EditHistory
from .audio import AUDIO_SUFFIXES
from .prefs import MODELS, NOMINAL_MINUTES, Prefs, reference_cost_usd
from .project import Project
from .splice import join_times, render
from .transcript import Transcript

WEB_DIR = Path(__file__).parent / "web"


# ---------------------------------------------------------------------------
# in-memory state
# ---------------------------------------------------------------------------


@dataclass
class Job:
    id: str
    kind: str
    project: str
    status: str = "running"        # running | done | error
    progress: float = 0.0
    message: str = ""
    result: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "id": self.id, "kind": self.kind, "project": self.project,
            "status": self.status, "progress": self.progress,
            "message": self.message, "result": self.result,
        }


@dataclass
class Session:
    """A project held open: its transcript, envelope and undo history."""

    project: Project
    transcript: Transcript | None = None
    envelope: Envelope | None = None
    history: EditHistory | None = None

    @classmethod
    def open(cls, project: Project) -> "Session":
        s = cls(project=project)
        if project.transcript_path.exists():
            s.transcript = project.load_transcript()
            s.envelope = project.load_envelope()
            if s.envelope is None:
                # Missing or corrupt cache -- rebuild it rather than fall back
                # to clamp-only cut points. Building it streams the file, so it
                # costs a second and a few megabytes, not a decoded episode.
                try:
                    info = probe(project.original_path)
                    s.envelope = Envelope.from_file(
                        project.original_path, info.sample_rate, info.channels
                    )
                    s.envelope.save(project.envelope_path)
                except Exception:
                    s.envelope = None  # degraded joins beat a window that will not open
        s.history = EditHistory(project.load_edl())
        return s

    def save(self) -> None:
        if self.history is not None:
            self.project.save_edl(self.history.edl)


class Store:
    def __init__(self, root: Path, credentials: Credentials | None = None):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.sessions: dict[str, Session] = {}
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()
        self.credentials = credentials or Credentials()
        self.prefs_path = self.root / "settings.json"

    def prefs(self) -> Prefs:
        return Prefs.load(self.prefs_path)

    def save_prefs(self, prefs: Prefs) -> None:
        prefs.save(self.prefs_path)

    def project_dirs(self) -> list[Path]:
        return sorted(
            (p for p in self.root.iterdir() if (p / "project.json").exists()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )

    def session(self, name: str) -> Session:
        safe = safe_name(name)
        with self.lock:
            if safe in self.sessions:
                return self.sessions[safe]
            root = self.root / safe
            if not (root / "project.json").exists():
                raise HTTPException(404, f"no project named {safe!r}")
            s = Session.open(Project.open(root))
            self.sessions[safe] = s
            return s

    def forget(self, name: str) -> None:
        self.sessions.pop(safe_name(name), None)


_ant_cache: dict[str, bool] = {}


def ant_signed_in() -> bool:
    """Whether `ant auth login` has a session the SDK could use.

    Cached: this shells out, and the page asks on every load.
    """
    if "ok" in _ant_cache:
        return _ant_cache["ok"]
    ok = False
    if shutil.which("ant"):
        try:
            done = subprocess.run(
                ["ant", "auth", "status"], capture_output=True, text=True, timeout=5
            )
            ok = done.returncode == 0 and "not" not in done.stdout.lower()[:200]
        except Exception:
            ok = False
    _ant_cache["ok"] = ok
    return ok


def time_left(elapsed: float, frac: float) -> str | None:
    """Plain words for how much longer, or None when it is too early to say.

    Transcribing an hour-long episode takes about twenty minutes, and the
    difference between a wait and a hang is being told which it is. The rate is
    steady enough after the first few percent that simple extrapolation is
    honest.
    """
    if frac <= 0.03 or frac >= 0.999:
        return None
    seconds = elapsed * (1.0 - frac) / frac
    if seconds < 90:
        return "under a minute left"
    minutes = int(round(seconds / 60.0))
    if minutes <= 1:
        return "about a minute left"
    return f"about {minutes} minutes left"


def friendly_error(exc: Exception) -> str:
    """Turn a library's exception into a sentence for someone who did not ask
    for a stack trace.

    The raw text is kept on the job as `detail`; this is only what is shown.
    """
    name = exc.__class__.__name__
    text = str(exc)
    low = text.lower()

    if name == "FFmpegMissing" or "ffmpeg" in low and "not found" in low:
        return "ffmpeg is not installed. See the README for the one-line install."
    if "invalid x-api-key" in low or "authentication_error" in low or name == "AuthenticationError":
        return "The AI key was rejected. Check ANTHROPIC_API_KEY and try again."
    if "credit balance" in low or "billing" in low:
        return "The Anthropic account is out of credit."
    if name == "RateLimitError" or "rate_limit" in low:
        return "The AI is busy right now. Wait a minute and try again."
    if name in ("APIConnectionError", "APITimeoutError") or "connection error" in low:
        return "Could not reach the AI. Check the internet connection."
    if isinstance(exc, MemoryError):
        return "Ran out of memory on this episode. Try a shorter one."
    if "no space left" in low:
        return ("This Mac is out of disk space. Exporting needs about 1.2 GB free"
                " for a 70-minute episode, freed again as soon as it finishes.")
    if isinstance(exc, FileNotFoundError):
        return f"A file is missing: {text}"
    return text or name


def display_names(session: Session) -> dict[str, str]:
    """Canonical label -> the name he gave it, for the labels actually present."""
    if session.transcript is None:
        return {}
    given = session.project.speaker_names()
    present = {w.speaker for w in session.transcript.words if w.speaker}
    return {
        label: display_label(label, given)
        for label in sorted(present)
        if display_label(label, given) != label
    }


def speaker_state(session: Session) -> dict:
    """Who is in this episode, how much each says, and what he calls them."""
    from .diarize import available as diarization_available
    from .diarize import position_of, summary

    if session.transcript is None:
        return {
            "speakers": [],
            "names": {},
            "available": diarization_available(),
            "asked_for": session.project.voice_count(),
            "found": 0,
        }
    given = session.project.speaker_names()
    rows = []
    for label, seconds, words in summary(session.transcript):
        rows.append({
            "position": position_of(label) or label,
            "label": label,
            "name": display_label(label, given),
            "named": display_label(label, given) != label,
            "seconds": round(seconds, 1),
            "words": words,
        })
    return {
        "speakers": rows,
        "names": display_names(session),
        "available": diarization_available(),
        # How many voices he has pinned, 0 meaning "work it out". The window
        # needs this to show the control in the right state, and to tell the
        # difference between "auto found one voice" and "he said one voice".
        "asked_for": session.project.voice_count(),
        "found": len(rows),
    }


def speaker_count(payload: dict | None, default: int = 0) -> int:
    """How many voices the caller says are in the episode. 0 = work it out.

    Shared by the relabel endpoint and by transcription, so a typo is
    answered the same way whichever one he reached it through.
    """
    requested = (payload or {}).get("n_speakers", default)
    if isinstance(requested, bool) or not isinstance(requested, (int, float, str)):
        raise HTTPException(400, "n_speakers must be a whole number")
    try:
        n = int(requested)
    except (TypeError, ValueError):
        raise HTTPException(400, "n_speakers must be a whole number")
    # An upper bound because the cost is real and a typo should not
    # become a ten-minute clustering run on a long episode.
    if not 0 <= n <= 10:
        raise HTTPException(400, "n_speakers must be between 0 and 10 (0 = work it out)")
    return n


def safe_name(name: str) -> str:
    """Project names become directory names, so keep them boring."""
    cleaned = re.sub(r"[^A-Za-z0-9._ -]", "_", (name or "").strip())
    cleaned = cleaned.strip(". ")
    if not cleaned or ".." in cleaned:
        raise HTTPException(400, f"invalid project name: {name!r}")
    return cleaned


# ---------------------------------------------------------------------------
# computed views
# ---------------------------------------------------------------------------


def plan(session: Session, settings: Settings) -> dict:
    """The current edit plan: what is removed, how long the result is."""
    history = session.history
    assert history is not None
    if session.transcript is None:
        return {
            "cuts": [c.to_dict() for c in history.edl.cuts],
            "removals": [], "joins": [], "skipped": [],
            "inserts": [i.to_dict() for i in history.edl.inserts],
            "added_seconds": 0.0, "final_seconds": 0.0,
            "n_proposed": sum(1 for c in history.edl.cuts if c.proposed),
            "original_seconds": 0.0, "edited_seconds": 0.0,
            "can_undo": history.can_undo, "can_redo": history.can_redo,
            "undo_label": history.undo_label, "redo_label": history.redo_label,
        }

    tr = session.transcript
    removals, regions, skipped = plan_removals(
        history.edl.cuts, tr, settings.splice, session.envelope
    )
    out_len = edited_duration(regions, settings.splice)
    split = removal_breakdown(history.edl.cuts, tr, settings.splice, session.envelope)

    cuts = []
    for c in history.edl.cuts:
        d = c.to_dict()
        if tr.has_word(c.start_word_id) and tr.has_word(c.end_word_id):
            d["start_seconds"] = tr.word(c.start_word_id).start
            d["end_seconds"] = tr.word(c.end_word_id).end
            d["text"] = tr.text_between(c.start_word_id, c.end_word_id)
        cuts.append(d)

    return {
        "cuts": cuts,
        "removals": [{"start": r.start, "end": r.end} for r in removals],
        "joins": join_times(regions, settings.splice),
        "skipped": [
            {"cut_id": c.id, "reason": why,
             "text": tr.text_between(c.start_word_id, c.end_word_id)
             if tr.has_word(c.start_word_id) else ""}
            for c, why in skipped
        ],
        "original_seconds": tr.duration,
        "edited_seconds": out_len,
        # What is added, and what the episode actually comes to once it is.
        # `edited_seconds` stays what the cuts alone leave, because every
        # other number on the screen is measured against it.
        "inserts": [i.to_dict() for i in history.edl.inserts],
        "added_seconds": sum(i.length for i in history.edl.inserts if i.enabled),
        "final_seconds": out_len + sum(
            i.length for i in history.edl.inserts if i.enabled
        ),
        # Suggestions still waiting for an answer. They remove nothing, so
        # they are nowhere in the numbers above -- which is the point.
        "n_proposed": sum(1 for c in history.edl.cuts if c.proposed),
        "cut_seconds": split["cut_seconds"],
        "pause_seconds": split["pause_seconds"],
        "n_pauses": split["n_pauses"],
        "can_undo": history.can_undo,
        "can_redo": history.can_redo,
        "undo_label": history.undo_label,
        "redo_label": history.redo_label,
    }


def project_summary(root: Path) -> dict:
    try:
        project = Project.open(root)
        meta = project.meta
    except Exception:
        return {"name": root.name, "broken": True}

    out: dict[str, Any] = {
        "name": root.name,
        "created": meta.get("created"),
        "source_path": meta.get("source_path"),
        "has_transcript": project.transcript_path.exists(),
        "has_envelope": project.envelope_path.exists(),
        "exports": sorted(p.name for p in project.exports_dir.glob("*")
                          if p.is_file() and not p.name.startswith(".")),
    }
    if project.transcript_path.exists():
        import json

        try:
            data = json.loads(project.transcript_path.read_text(encoding="utf-8"))
            out["duration"] = data.get("duration", 0.0)
            out["n_words"] = len(data.get("words", []))
        except Exception:
            pass
    out["n_cuts"] = len(project.load_edl().cuts)
    return out


# ---------------------------------------------------------------------------
# range-aware file serving (the <audio> element needs it to seek)
# ---------------------------------------------------------------------------

_RANGE = re.compile(r"bytes=(\d*)-(\d*)")


def ranged_file(path: Path, request: Request, media_type: str | None = None) -> Response:
    if not path.is_file():
        raise HTTPException(404, f"{path.name} not found")
    size = path.stat().st_size
    header = request.headers.get("range")
    media_type = media_type or _guess_type(path)

    if not header:
        return FileResponse(path, media_type=media_type,
                            headers={"Accept-Ranges": "bytes"})

    m = _RANGE.match(header.strip())
    if not m:
        raise HTTPException(416, "bad range")
    raw_start, raw_end = m.group(1), m.group(2)
    if raw_start == "" and raw_end == "":
        raise HTTPException(416, "bad range")
    if raw_start == "":                      # suffix range: last N bytes
        length = min(int(raw_end), size)
        start, end = size - length, size - 1
    else:
        start = int(raw_start)
        end = int(raw_end) if raw_end else size - 1
    end = min(end, size - 1)
    if start > end or start >= size:
        return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})

    def stream():
        remaining = end - start + 1
        with open(path, "rb") as fh:
            fh.seek(start)
            while remaining > 0:
                chunk = fh.read(min(64 * 1024, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    # Streamed, not buffered: a browser asks for an open-ended range first,
    # which on a 70-minute episode is the whole file.
    return StreamingResponse(
        stream(),
        status_code=206,
        media_type=media_type,
        headers={
            "Content-Range": f"bytes {start}-{end}/{size}",
            "Accept-Ranges": "bytes",
            "Content-Length": str(end - start + 1),
        },
    )


def _guess_type(path: Path) -> str:
    return {
        ".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4",
        ".aac": "audio/aac", ".flac": "audio/flac", ".ogg": "audio/ogg",
    }.get(path.suffix.lower(), "application/octet-stream")


# ---------------------------------------------------------------------------
# app
# ---------------------------------------------------------------------------


def create_app(
    projects_root: Path | None = None,
    credentials: Credentials | None = None,
    attempt_counter: object | None = None,
) -> FastAPI:
    """`credentials` is injectable so tests never touch the real Keychain.

    `attempt_counter` is injectable because a hosted deployment has to share
    the failed-sign-in count across containers for the lockout to mean
    anything; see podcut.auth.Attempts.
    """
    root = Path(projects_root or os.environ.get("PODCUT_PROJECTS")
                or Path.home() / "Podcut").expanduser()
    store = Store(root, credentials)

    #: Read once at startup, before anything can overwrite it, and handed to
    #: the window the first time it asks. If an update was just installed the
    #: file is there; a normal start leaves this empty.
    just_updated: dict[str, str] = {}

    #: The launch check runs once, in the background, and the window asks for
    #: the answer. Doing it per-request would hit the network every time the
    #: page polled; doing it synchronously at startup would delay the window
    #: behind someone else's web server.
    update_status: dict[str, Any] = {"done": False, "status": None}

    def _check_for_update() -> None:
        from .update import UpdateConfig, check

        try:
            update_status["status"] = check(UpdateConfig.from_env())
        except Exception:                                 # never fatal
            update_status["status"] = None
        finally:
            update_status["done"] = True

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        """Consume the update marker, then look for the next update.

        Both in this order and both off the request path: the marker has to be
        read before the first request can ask for it, and the check talks to
        the network, which must never be something the window waits behind.
        """
        from .update import take_applied

        try:
            version = take_applied()
        except Exception:
            version = ""
        if version:
            just_updated["version"] = version
        threading.Thread(target=_check_for_update, daemon=True,
                         name="podcut-update-check").start()
        yield

    app = FastAPI(title="podcut", version=__version__, lifespan=lifespan)
    app.state.store = store

    def settings() -> Settings:
        """Environment first (a developer meant it), then the saved settings."""
        base = Settings.from_env()
        prefs = store.prefs()

        llm = base.llm
        if "PODCUT_LLM_MODEL" not in os.environ:
            llm = replace(llm, model=prefs.model)
        if not llm.api_key:
            llm = replace(llm, api_key=store.credentials.read())

        splice = base.splice
        if "PODCUT_TRIM_SILENCE" not in os.environ:
            splice = replace(splice, trim_silence=prefs.trim_silence)

        loudnorm = base.loudnorm if "PODCUT_LOUDNORM" in os.environ else prefs.loudnorm
        return replace(base, llm=llm, splice=splice, loudnorm=loudnorm)

    def credential_state() -> dict:
        source = store.credentials.source()
        if source is None and ant_signed_in():
            source = "ant"
        return {
            "has_key": source is not None,
            "key_source": source,
            "key_hint": store.credentials.hint(),
            # An environment variable or an `ant auth login` session is not
            # ours to change, so the window must not offer to.
            "editable": source in (None, "keychain", "file"),
        }

    # -- the door --------------------------------------------------------

    #: On his Mac this is off and nothing changes: the server binds to
    #: 127.0.0.1 and the window is the only client. Hosted, it is the only
    #: thing between the open internet and his recordings.
    hosted = os.environ.get("PODCUT_HOSTED", "").strip().lower() in (
        "1", "true", "yes", "on"
    )
    auth = Auth.from_env()
    if auth.required and not auth.usable():
        raise RuntimeError(
            "This is set to require sign-in but has no passphrase to check "
            "against. Set PODCUT_PASSPHRASE_HASH (scripts/set_passphrase.py "
            "prints one), or unset PODCUT_HOSTED to run it locally."
        )
    attempts = Attempts(counter=attempt_counter)

    #: Reachable without a session. Everything not on this list is shut.
    #: An allow-list, because the failure mode of forgetting to add a route
    #: here is a visit to the sign-in page, and the failure mode of
    #: forgetting to add one to a deny-list is his audio on the internet.
    OPEN_PATHS = frozenset({"/", "/signin", "/api/signin", "/favicon.ico"})

    def signed_in(request: Request) -> bool:
        if not auth.required:
            return True
        return auth.valid(request.cookies.get(SESSION_COOKIE))

    @app.middleware("http")
    async def require_session(request: Request, call_next):
        path = request.url.path
        if (
            not auth.required
            or path in OPEN_PATHS
            or path.startswith("/static/")
            or signed_in(request)
        ):
            return await call_next(request)
        # The page asks for JSON and the browser asks for pages; answer each
        # in its own language rather than sending HTML to fetch().
        if path.startswith("/api/"):
            return JSONResponse({"error": "Please sign in again."}, status_code=401)
        return RedirectResponse("/signin", status_code=303)

    @app.get("/signin", response_class=HTMLResponse)
    def signin_page() -> HTMLResponse:
        return HTMLResponse((WEB_DIR / "signin.html").read_text(encoding="utf-8"))

    @app.post("/api/signin")
    def signin(payload: dict, response: Response) -> dict:
        if not auth.required:
            return {"ok": True}
        waiting = attempts.locked_for()
        if waiting:
            raise HTTPException(
                429, f"Too many tries. Wait {int(waiting // 60) + 1} minutes."
            )
        if not check_passphrase(str((payload or {}).get("passphrase", "")),
                                auth.stored_hash):
            attempts.record_failure()
            # One message for every kind of failure: a different one for
            # "no passphrase given" would tell a guesser when they are close.
            raise HTTPException(401, "That is not the passphrase.")
        attempts.record_success()
        response.set_cookie(
            SESSION_COOKIE, auth.issue(),
            max_age=SESSION_SECONDS, httponly=True,
            secure=auth.secure_cookies, samesite="lax", path="/",
        )
        return {"ok": True}

    @app.post("/api/signout")
    def signout(response: Response) -> dict:
        response.delete_cookie(SESSION_COOKIE, path="/")
        return {"ok": True}

    # -- the window ------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        if not signed_in(request):
            return RedirectResponse("/signin", status_code=303)
        return HTMLResponse((WEB_DIR / "index.html").read_text(encoding="utf-8"))

    if WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

    # -- environment -----------------------------------------------------

    @app.get("/api/health")
    def health(request: Request) -> dict:
        s = settings()
        # Not shutil.which: a bundled ffmpeg is not on PATH and counts.
        try:
            ff, _ = require_ffmpeg()
        except Exception:
            ff = None
        return {
            "version": __version__,
            # The page needs this for the handful of places where a tab in a
            # browser and the Mac window should not say the same thing.
            "hosted": hosted,
            "signed_in": signed_in(request),
            "projects_root": str(store.root),
            "ffmpeg": bool(ff),
            # So the file picker cannot drift from what import actually takes.
            "audio_suffixes": sorted(AUDIO_SUFFIXES),
            **credential_state(),
            "api_key": bool(s.llm.api_key),
            "whisper_model": s.whisper.model,
            "device": s.whisper.device,
            "llm_model": s.llm.model,
            "splice": {
                "tail_ms": s.splice.tail_ms, "lead_in_ms": s.splice.lead_in_ms,
                "snap_window_ms": s.splice.snap_window_ms,
                "crossfade_ms": s.splice.crossfade_ms,
                "max_pause_s": s.splice.max_pause_s,
                "target_pause_s": s.splice.target_pause_s,
                "trim_silence": s.splice.trim_silence,
            },
        }

    # -- projects --------------------------------------------------------

    @app.get("/api/projects")
    def list_projects() -> list[dict]:
        return [project_summary(p) for p in store.project_dirs()]

    @app.post("/api/projects/{name}/rename")
    def rename_project(name: str, payload: dict) -> dict:
        """Rename an episode. The folder name is the episode name."""
        old = store.root / safe_name(name)
        if not (old / "project.json").exists():
            raise HTTPException(404, f"no project named {name!r}")
        wanted = safe_name(str((payload or {}).get("name", "")))
        new_dir = store.root / wanted
        # safe_name already refuses "..", but the check that matters is where
        # the path actually lands, not what it looks like.
        if new_dir.parent.resolve() != store.root.resolve():
            raise HTTPException(400, "an episode name cannot contain a folder")
        if new_dir == old:
            return project_summary(old)
        if new_dir.exists():
            raise HTTPException(409, f"there is already an episode called {wanted!r}")

        store.forget(name)
        old.rename(new_dir)
        return project_summary(new_dir)

    @app.delete("/api/projects/{name}")
    def delete_project(name: str) -> dict:
        """Put an episode aside. Nothing is erased.

        It moves to a `.deleted` folder beside the episodes rather than being
        removed, because the one thing this app promises is that it never
        destroys a recording -- and the original is the only copy of it some
        of these will have. The folder starts with a dot, so it does not come
        back in the list.
        """
        root = store.root / safe_name(name)
        if not (root / "project.json").exists():
            raise HTTPException(404, f"no project named {name!r}")

        bin_dir = store.root / ".deleted"
        bin_dir.mkdir(exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        moved = bin_dir / f"{root.name}-{stamp}"
        store.forget(name)
        root.rename(moved)
        return {"deleted": root.name, "kept_at": str(moved)}

    @app.post("/api/projects/import")
    def import_audio(payload: dict) -> dict:
        """Create a project from a file already on this machine.

        Local only, and refused outright when hosted. "A file already on this
        machine" means the server's disk, which on his Mac is his disk and
        on a server is the server's -- so hosted, this would be a signed-in
        reader of arbitrary server files rather than an import. Drag-and-drop
        goes through /api/projects/upload, which takes bytes and no path.
        """
        if hosted:
            raise HTTPException(
                403, "This copy takes uploads rather than file paths."
            )
        raw = (payload or {}).get("path", "")
        if not raw:
            raise HTTPException(400, "no path given")
        src = Path(raw).expanduser()
        if not src.is_file():
            raise HTTPException(400, f"no such file: {src}")
        if src.suffix.lower() not in AUDIO_SUFFIXES:
            raise HTTPException(400, f"{src.suffix} is not an audio file I can read")
        require_ffmpeg()
        try:
            probe(src)
        except Exception as exc:
            raise HTTPException(400, f"could not read audio from that file: {exc}")

        name = safe_name(payload.get("name") or src.stem)
        target = store.root / name
        if (target / "project.json").exists():
            raise HTTPException(409, f"a project named {name!r} already exists")
        Project.create(src, target)
        store.forget(name)
        return project_summary(target)

    @app.post("/api/projects/upload")
    async def upload_audio(file: UploadFile = File(...)) -> dict:
        """Fallback for drag-and-drop, where only the bytes are available."""
        suffix = Path(file.filename or "audio").suffix.lower()
        if suffix not in AUDIO_SUFFIXES:
            raise HTTPException(400, f"{suffix or 'that file'} is not an audio file I can read")
        name = safe_name(Path(file.filename or "episode").stem)
        target = store.root / name
        if (target / "project.json").exists():
            raise HTTPException(409, f"a project named {name!r} already exists")

        staging = store.root / f".upload-{uuid.uuid4().hex[:8]}{suffix}"
        try:
            with open(staging, "wb") as fh:
                while chunk := await file.read(1 << 20):
                    fh.write(chunk)
            require_ffmpeg()
            probe(staging)
            Project.create(staging, target)
        except HTTPException:
            raise
        except Exception as exc:
            shutil.rmtree(target, ignore_errors=True)
            raise HTTPException(400, f"could not read audio from that file: {exc}")
        finally:
            staging.unlink(missing_ok=True)
        store.forget(name)
        return project_summary(target)

    @app.get("/api/projects/{name}")
    def get_project(name: str) -> dict:
        session = store.session(name)
        out = project_summary(session.project.root)
        out["instructions"] = session.project.instructions
        out["plan"] = plan(session, settings())
        return out

    @app.get("/api/projects/{name}/transcript")
    def get_transcript(name: str) -> dict:
        session = store.session(name)
        if session.transcript is None:
            raise HTTPException(409, "this project has no transcript yet")
        # The display names go with it, so the page has one lookup to do and
        # the transcript itself stays as it was transcribed.
        return {
            **session.transcript.to_dict(),
            "speaker_names": display_names(session),
        }

    @app.get("/api/projects/{name}/speakers")
    def get_speakers(name: str) -> dict:
        return speaker_state(store.session(name))

    @app.put("/api/projects/{name}/speakers")
    def put_speakers(name: str, payload: dict) -> dict:
        """Rename the voices. Keyed by position, so "1" is whoever talks most.

        The names given are merged into the ones already saved, and an empty
        name clears one: the window renames one voice at a time and must not
        have to send back the others to keep them.
        """
        session = store.session(name)
        names = (payload or {}).get("names")
        if not isinstance(names, dict):
            raise HTTPException(400, "expected {\"names\": {\"1\": \"...\"}}")
        cleaned = dict(session.project.speaker_names())
        for key, value in names.items():
            position = str(key).strip()
            if not position.isdigit():
                raise HTTPException(400, f"speaker keys are positions, not {key!r}")
            text = str(value or "").strip()[:40]
            if text:
                cleaned[position] = text
            else:
                cleaned.pop(position, None)
        session.project.save_speaker_names(cleaned)
        return speaker_state(session)

    @app.post("/api/projects/{name}/relabel")
    def relabel_speakers(name: str, payload: dict) -> dict:
        """Work out who is speaking again, told how many voices there are.

        Auto-detection is good but not reliable -- README section 8 measured
        it, and being told the number came out turn-for-turn identical to the
        best auto result. The number was only reachable through
        PODCUT_SPEAKERS, an environment variable, which is no use to the
        person actually editing: when the labels come out wrong he has no way
        to say so. This is that way.

        Re-labelling only re-runs diarization and re-applies labels. The
        transcript's words, ids and timings are untouched, so nothing he has
        already cut moves, and there is no second transcription to wait for.
        """
        # The number is checked first, before the project is even looked at:
        # a typo should come back as a complaint about the typo, whatever
        # state the episode is in.
        n_speakers = speaker_count(payload)

        session = store.session(name)
        if session.transcript is None:
            raise HTTPException(409, "transcribe it first")

        s = settings()
        # Read these out here, on the request thread. Inside the job the
        # session may already have been forgotten, and reaching back through
        # it would be a race for no reason -- neither value changes.
        transcript = session.transcript
        audio_path = str(session.project.original_path)
        project = session.project

        def work(job: Job) -> None:
            from dataclasses import replace

            from .diarize import DiarizationUnavailable, diarize, label

            cfg = replace(s.diarize, n_speakers=n_speakers)

            def progress(frac: float, msg: str) -> None:
                job.progress = min(0.95, frac)
                job.message = msg

            try:
                turns = diarize(audio_path, cfg, progress)
            except DiarizationUnavailable as exc:
                # A plain error, not HTTPException: this runs on the job's
                # own thread, where a response has already gone out and an
                # HTTPException would just be swallowed as a 500-shaped
                # nothing. start_job turns this into job.message instead.
                raise RuntimeError(str(exc)) from exc

            relabelled = label(transcript, turns)
            relabelled.save(project.transcript_path)
            project.save_voice_count(n_speakers)
            store.forget(name)

            found = len({w.speaker for w in relabelled.words if w.speaker})
            job.progress = 1.0
            job.message = f"{found} {'voice' if found == 1 else 'voices'}"
            job.result["n_voices"] = found

        return start_job("relabel", name, work).to_dict()

    @app.get("/api/projects/{name}/audio")
    def get_audio(name: str, request: Request) -> Response:
        session = store.session(name)
        return ranged_file(session.project.original_path, request)

    # -- the timeline: the episode, plus whatever has been added to it ----

    def media_path(session, file: str) -> Path:
        """Resolve a media file name, refusing anything that leaves the folder.

        The name comes off the wire, so it is checked by where it lands, not
        by what it looks like: resolve it and require the media folder to be
        its parent.
        """
        folder = session.project.media_dir
        candidate = (folder / file).resolve()
        if candidate.parent != folder.resolve() or not candidate.is_file():
            raise HTTPException(404, f"no audio called {file!r}")
        return candidate

    def timeline_of(session, settings_now):
        from . import timeline as tl

        if session.transcript is None:
            raise HTTPException(409, "no transcript yet")
        clips, skipped = tl.build(
            session.transcript, session.history.edl, settings_now.splice,
            session.envelope,
            episode_path=session.project.original_path,
            media_dir=session.project.media_dir,
        )
        return clips, skipped

    @app.get("/api/projects/{name}/timeline")
    def get_timeline(name: str) -> dict:
        """The finished episode, clip by clip, for the editor view."""
        session = store.session(name)
        from . import timeline as tl

        clips, skipped = timeline_of(session, settings())
        return {
            "clips": [c.to_dict() for c in clips],
            "length": tl.total_length(clips),
            "original_seconds": session.transcript.duration,
            "inserts": [i.to_dict() for i in session.history.edl.inserts],
            "skipped": [{"cut_id": c.id, "reason": why} for c, why in skipped],
        }

    @app.get("/api/projects/{name}/waveform")
    def get_waveform(name: str, start: float = 0.0, end: float = 0.0,
                     n: int = 1200, file: str = "") -> dict:
        """Loudness across a span, for drawing. `file` picks an added clip."""
        session = store.session(name)
        if file:
            path = media_path(session, file)
            from .envelope import Envelope
            from .audio import probe

            info = probe(path)
            env = Envelope.from_file(path, info.sample_rate, info.channels)
            whole = info.duration
        else:
            if session.envelope is None:
                raise HTTPException(409, "no envelope yet")
            env, whole = session.envelope, session.transcript.duration

        lo = max(0.0, start)
        hi = whole if end <= lo else min(end, whole)
        return {"start": lo, "end": hi, "duration": whole,
                "levels": env.levels_between(lo, hi, n)}

    @app.get("/api/projects/{name}/media/{file}")
    def get_media(name: str, file: str, request: Request) -> Response:
        session = store.session(name)
        return ranged_file(media_path(session, file), request)

    @app.post("/api/projects/{name}/media")
    def add_media(name: str, payload: dict) -> dict:
        """Copy an audio file into the episode, ready to be put somewhere."""
        session = store.session(name)
        raw = (payload or {}).get("path", "")
        if not isinstance(raw, str) or not raw.strip():
            raise HTTPException(400, "give the path of an audio file")
        src = Path(raw).expanduser()
        if not src.is_file():
            raise HTTPException(404, f"no file at {raw}")
        if src.suffix.lower() not in AUDIO_SUFFIXES:
            raise HTTPException(400, f"{src.suffix} is not an audio file this can read")
        return media_info(session, session.project.add_media(src,
                                                             payload.get("name") or None))

    @app.post("/api/projects/{name}/media/upload")
    async def upload_media(name: str, file: UploadFile = File(...)) -> dict:
        session = store.session(name)
        suffix = Path(file.filename or "audio").suffix.lower()
        if suffix not in AUDIO_SUFFIXES:
            raise HTTPException(400, f"{suffix or 'that'} is not an audio file this can read")
        session.project.media_dir.mkdir(parents=True, exist_ok=True)
        # Landed in a temporary file first, so a failed upload never leaves a
        # half-written clip in the episode for somebody to put on air.
        tmp = session.project.media_dir / f".incoming-{uuid.uuid4().hex[:8]}{suffix}"
        try:
            with tmp.open("wb") as out:
                shutil.copyfileobj(file.file, out)
            got = session.project.add_media(tmp, Path(file.filename or "audio").stem)
        finally:
            tmp.unlink(missing_ok=True)
        return media_info(session, got)

    def media_info(session, path: Path) -> dict:
        from .audio import probe

        try:
            info = probe(path)
            duration = info.duration
        except Exception:
            duration = 0.0
        return {"file": path.name, "duration": duration}

    # -- audio put into the episode ---------------------------------------

    @app.post("/api/projects/{name}/inserts")
    def add_insert(name: str, payload: dict) -> dict:
        """Put a piece of audio into the episode, in front of a word."""
        session = store.session(name)
        if session.transcript is None:
            raise HTTPException(409, "transcribe it first")
        body = payload or {}
        path = media_path(session, str(body.get("file", "")))

        where = body.get("before_word_id", -1)
        try:
            before = int(where)
        except (TypeError, ValueError):
            raise HTTPException(400, "before_word_id must be a word id, or -1 for the end")
        if before >= 0 and not session.transcript.has_word(before):
            raise HTTPException(400, f"there is no word {before} in this episode")

        from .audio import probe
        from .edl import Insert

        try:
            duration = probe(path).duration
        except Exception as exc:
            raise HTTPException(400, f"could not read that audio ({exc})")

        ins = Insert.new(
            file=path.name,
            label=str(body.get("label") or path.stem.replace("_", " ")),
            before_word_id=before,
            duration=duration,
        )
        session.history.add_insert(ins, session.transcript)
        session.save()
        return plan(session, settings())

    @app.post("/api/projects/{name}/inserts/{insert_id}")
    def change_insert(name: str, insert_id: str, payload: dict | None = None) -> dict:
        """Move it, trim it, rename it, change its level, or switch it off."""
        session = store.session(name)
        if session.transcript is None:
            raise HTTPException(409, "transcribe it first")
        body = payload or {}
        found = next(
            (i for i in session.history.edl.inserts if i.id == insert_id), None
        )
        if found is None:
            raise HTTPException(404, f"no added audio with id {insert_id!r}")

        changes: dict = {}
        what = []
        if "before_word_id" in body:
            try:
                before = int(body["before_word_id"])
            except (TypeError, ValueError):
                raise HTTPException(400, "before_word_id must be a word id, or -1")
            if before >= 0 and not session.transcript.has_word(before):
                raise HTTPException(400, f"there is no word {before} in this episode")
            changes["before_word_id"] = before
            what.append("move")
        for key in ("start_at", "end_at"):
            if key in body:
                value = body[key]
                if value is None:
                    changes[key] = None if key == "end_at" else 0.0
                    continue
                try:
                    t = float(value)
                except (TypeError, ValueError):
                    raise HTTPException(400, f"{key} must be a number of seconds")
                if t != t or t < 0 or (found.duration and t > found.duration + 0.001):
                    raise HTTPException(400, f"{key} is outside that audio")
                changes[key] = t
                what.append("trim")
        if "label" in body:
            changes["label"] = str(body["label"])[:60]
            what.append("rename")
        if "gain_db" in body:
            try:
                gain = float(body["gain_db"])
            except (TypeError, ValueError):
                raise HTTPException(400, "gain_db must be a number")
            if not -40.0 <= gain <= 12.0:
                raise HTTPException(400, "gain_db must be between -40 and 12")
            changes["gain_db"] = gain
            what.append("level")
        if "enabled" in body:
            changes["enabled"] = bool(body["enabled"])
            what.append("on" if changes["enabled"] else "off")
        if not changes:
            raise HTTPException(400, "nothing to change")

        start = changes.get("start_at", found.start_at)
        end = changes.get("end_at", found.end_at)
        if end is not None and end <= start:
            raise HTTPException(400, "it has to end after it starts")

        label = f"{'/'.join(dict.fromkeys(what))} {found.label or 'audio'}"
        session.history.update_insert(insert_id, label, **changes)
        session.save()
        return plan(session, settings())

    @app.delete("/api/projects/{name}/inserts/{insert_id}")
    def delete_insert(name: str, insert_id: str) -> dict:
        """Take it out of the episode. The file itself stays in the folder."""
        session = store.session(name)
        if not session.history.remove_insert(insert_id):
            raise HTTPException(404, f"no added audio with id {insert_id!r}")
        session.save()
        return plan(session, settings())

    @app.post("/api/projects/{name}/cuts/time")
    def cut_by_time(name: str, payload: dict) -> dict:
        """Cut a span chosen on the timeline, not in the words."""
        session = store.session(name)
        if session.transcript is None:
            raise HTTPException(409, "transcribe it first")
        body = payload or {}
        try:
            start, end = float(body["start"]), float(body["end"])
        except (KeyError, TypeError, ValueError):
            raise HTTPException(400, "give start and end, in seconds")
        if start != start or end != end:
            raise HTTPException(400, "give start and end, in seconds")
        try:
            session.history.add_time_cut(start, end, session.transcript)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        session.save()
        return plan(session, settings())

    @app.get("/api/projects/{name}/exports/{filename}")
    def get_export(
        name: str, filename: str, request: Request, download: int = 0
    ) -> Response:
        """The finished episode. `?download=1` saves it instead of playing it.

        Without the header a browser recognises an mp3 and plays it in a tab,
        which is the wrong end of the job: the point of pressing Save is to
        end up with a file. The Mac app shows it in the Finder instead and
        never asks for this.
        """
        session = store.session(name)
        safe = Path(filename).name
        path = session.project.exports_dir / safe
        response = ranged_file(path, request)
        if download:
            # The episode's own name, not "original.mp3" or a job id -- he
            # is about to upload this to a podcast host.
            stem = safe_name(name) or "episode"
            response.headers["Content-Disposition"] = (
                f'attachment; filename="{stem}{Path(safe).suffix}"'
            )
        return response

    # -- editing ---------------------------------------------------------

    @app.get("/api/projects/{name}/plan")
    def get_plan(name: str) -> dict:
        return plan(store.session(name), settings())

    @app.post("/api/projects/{name}/cuts")
    def add_cut(name: str, payload: dict) -> dict:
        session = store.session(name)
        if session.transcript is None:
            raise HTTPException(409, "no transcript yet")
        try:
            start = int(payload["start_word_id"])
            end = int(payload["end_word_id"])
        except (KeyError, TypeError, ValueError):
            raise HTTPException(400, "start_word_id and end_word_id are required integers")
        try:
            session.history.add_manual_cut(start, end, session.transcript)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        session.save()
        return plan(session, settings())

    @app.post("/api/projects/{name}/cuts/{cut_id}/enabled")
    def set_cut_enabled(name: str, cut_id: str, payload: dict) -> dict:
        session = store.session(name)
        if session.transcript is None:
            raise HTTPException(409, "no transcript yet")
        enabled = bool((payload or {}).get("enabled", True))
        if not session.history.set_enabled(cut_id, enabled, session.transcript):
            raise HTTPException(404, f"no cut with id {cut_id!r}")
        session.save()
        return plan(session, settings())

    @app.get("/api/projects/{name}/cuts/{cut_id}/edges")
    def cut_edges(name: str, cut_id: str, n: int = 700) -> dict:
        """Everything the trim panel needs to show one cut's edges.

        A word boundary is often not a clean place to cut: the end of one word
        and the start of the next are spoken as a single sound, and no choice
        of millisecond sounds right. This hands him the loudness and the words
        either side so he can put the edge where his ear says, not where the
        word list says.
        """
        session = store.session(name)
        if session.transcript is None:
            raise HTTPException(409, "no transcript yet")
        cut = next((c for c in session.history.edl.cuts if c.id == cut_id), None)
        if cut is None:
            raise HTTPException(404, f"no cut with id {cut_id!r}")

        from .cutpoints import edges_for

        tr, cfg = session.transcript, settings().splice
        auto = edges_for(cut, tr, cfg, session.envelope, by_hand=False)
        now = edges_for(cut, tr, cfg, session.envelope)
        if isinstance(auto, str):
            raise HTTPException(409, auto)
        if isinstance(now, str):
            now = auto

        # The window he can drag inside. Wide enough to reach into the
        # neighbouring word, which is the point, and no wider: a handle that
        # can travel a long way can silently swallow whole words.
        reach = 0.6
        lo = max(0.0, min(auto[0], now[0]) - reach)
        hi = min(tr.duration, max(auto[1], now[1]) + reach)

        words = [
            {"text": w.text, "start": w.start, "end": w.end,
             "cut": tr.position(cut.start_word_id) <= i <= tr.position(cut.end_word_id)}
            for i, w in enumerate(tr.words)
            if w.end > lo and w.start < hi
        ]
        levels = (
            session.envelope.levels_between(lo, hi, n)
            if session.envelope is not None else []
        )
        return {
            "cut_id": cut.id,
            "window": {"start": lo, "end": hi},
            "automatic": {"start": auto[0], "end": auto[1]},
            "now": {"start": now[0], "end": now[1]},
            "by_hand": cut.start_at is not None or cut.end_at is not None,
            "min_cut_s": cfg.min_cut_s,
            "levels": levels,
            "words": words,
        }

    @app.post("/api/projects/{name}/cuts/{cut_id}/edges")
    def set_cut_edges(name: str, cut_id: str, payload: dict | None = None) -> dict:
        """Place this cut's edges by hand, or hand them back to the maths."""
        session = store.session(name)
        if session.transcript is None:
            raise HTTPException(409, "no transcript yet")
        body = payload or {}

        def seconds(key: str) -> float | None:
            if body.get("reset") or body.get(key) is None:
                return None
            try:
                t = float(body[key])
            except (TypeError, ValueError):
                raise HTTPException(400, f"{key} must be a number of seconds")
            if t != t or t < 0 or t > session.transcript.duration:
                raise HTTPException(400, f"{key} is outside the episode")
            return t

        start, end = seconds("start"), seconds("end")
        if start is not None and end is not None and end <= start:
            raise HTTPException(400, "the cut has to end after it starts")
        if not session.history.set_cut_edges(cut_id, start, end, session.transcript):
            raise HTTPException(404, f"no cut with id {cut_id!r}")
        session.save()
        return plan(session, settings())

    @app.post("/api/projects/{name}/cuts/tidy")
    def set_tidy(name: str, payload: dict | None = None) -> dict:
        """Switch the whole filler-and-stutter group on or off at once.

        He decides about the group, not about 186 separate words, which is
        why this is one request and one undo step.
        """
        session = store.session(name)
        if session.transcript is None:
            raise HTTPException(409, "no transcript yet")
        enabled = bool((payload or {}).get("enabled", True))
        n = session.history.set_tidy_enabled(enabled)
        session.save()
        out = plan(session, settings())
        out["n_tidy"] = n
        return out

    @app.post("/api/projects/{name}/undo")
    def undo(name: str) -> dict:
        session = store.session(name)
        label = session.history.undo()
        session.save()
        out = plan(session, settings())
        out["undone"] = label
        return out

    @app.post("/api/projects/{name}/redo")
    def redo(name: str) -> dict:
        session = store.session(name)
        label = session.history.redo()
        session.save()
        out = plan(session, settings())
        out["redone"] = label
        return out

    @app.post("/api/projects/{name}/restore-all")
    def restore_all(name: str) -> dict:
        session = store.session(name)
        if session.transcript is None:
            raise HTTPException(409, "no transcript yet")
        session.history.restore_all(session.transcript)
        session.save()
        return plan(session, settings())

    @app.put("/api/projects/{name}/instructions")
    def put_instructions(name: str, payload: dict) -> dict:
        session = store.session(name)
        session.project.save_instructions(str((payload or {}).get("text", "")))
        return {"ok": True}

    # -- preview ---------------------------------------------------------

    @app.get("/api/projects/{name}/preview/{index}.wav")
    def preview_join(name: str, index: int, context: float = 1.5) -> Response:
        """The audio around one join, rendered exactly as the export would.

        Only the two short windows either side of the removal are decoded, so
        this stays instant on a 70-minute episode.
        """
        session = store.session(name)
        if session.transcript is None:
            raise HTTPException(409, "no transcript yet")
        s = settings()
        removals, regions, _ = plan_removals(
            session.history.edl.cuts, session.transcript, s.splice, session.envelope
        )
        if not 0 <= index < len(removals):
            raise HTTPException(404, f"no join {index}; there are {len(removals)}")

        removal = removals[index]
        info = probe(session.project.original_path)
        win_start = max(0.0, removal.start - context)
        win_end = min(info.duration, removal.end + context)

        samples, sr, _ = decode_window(session.project.original_path, win_start, win_end)
        local = [
            Interval(0.0, removal.start - win_start),
            Interval(removal.end - win_start, win_end - win_start),
        ]
        local = [iv for iv in local if iv.duration > 0.001]
        clip = render(samples, sr, local, s.splice)

        tmp = session.project.exports_dir / f".preview-{index}.wav"
        write_wav(clip, sr, tmp)
        data = tmp.read_bytes()
        tmp.unlink(missing_ok=True)
        return Response(content=data, media_type="audio/wav",
                        headers={"Cache-Control": "no-store"})

    # -- settings --------------------------------------------------------

    @app.get("/api/settings")
    def get_settings() -> dict:
        prefs = store.prefs()
        return {
            **credential_state(),
            **prefs.to_dict(),
            "models": [
                {**m, "reference_usd": reference_cost_usd(m)} for m in MODELS
            ],
            "reference_minutes": NOMINAL_MINUTES,
            "console_url": "https://console.anthropic.com/settings/keys",
        }

    @app.put("/api/settings")
    def put_settings(payload: dict) -> dict:
        prefs = store.prefs()
        payload = payload or {}
        if "model" in payload:
            if payload["model"] not in {m["id"] for m in MODELS}:
                raise HTTPException(400, f"unknown model {payload['model']!r}")
            prefs.model = payload["model"]
        if "loudnorm" in payload:
            prefs.loudnorm = bool(payload["loudnorm"])
        if "trim_silence" in payload:
            prefs.trim_silence = bool(payload["trim_silence"])
        store.save_prefs(prefs)
        store.sessions.clear()      # plans depend on trim_silence
        return {**credential_state(), **prefs.to_dict()}

    @app.put("/api/settings/key")
    def put_key(payload: dict) -> dict:
        """Save a key, then check it. The key itself is never echoed back."""
        from .credentials import check

        if not credential_state()["editable"]:
            raise HTTPException(
                409,
                "The key is coming from the environment, so it cannot be "
                "changed here.",
            )
        try:
            store.credentials.save(str((payload or {}).get("key", "")))
        except ValueError as exc:
            raise HTTPException(400, str(exc))

        ok, message = check(store.credentials.read(), store.prefs().model)
        return {**credential_state(), "ok": ok, "message": message}

    @app.post("/api/settings/key/check")
    def check_key() -> dict:
        from .credentials import check

        ok, message = check(store.credentials.read(), store.prefs().model)
        return {**credential_state(), "ok": ok, "message": message}

    @app.delete("/api/settings/key")
    def delete_key() -> dict:
        if not credential_state()["editable"]:
            raise HTTPException(409, "That key does not live here, so it cannot be removed.")
        store.credentials.forget()
        return credential_state()

    # ---------------------------------------------------------- updates

    @app.get("/api/update")
    def get_update() -> dict:
        """What the window needs to decide whether to show the banner.

        `checking` lets the page tell "no update" from "do not know yet", so
        the banner appears when the answer arrives instead of flickering.
        """
        from .update import Status, UpdateConfig, current_version

        status = update_status["status"]
        if status is None:
            cfg = UpdateConfig.from_env()
            status = Status(current=current_version(), enabled=cfg.enabled)
        return {
            "checking": not update_status["done"],
            "current": status.current,
            "enabled": status.enabled,
            "available": status.available,
            "version": status.version,
            "notes": status.notes,
            "needs_installer": status.needs_installer,
            "can_apply": status.can_apply,
            "problem": status.problem,
            # Set once, after a restart that followed an update, so the window
            # can say why it reopened looking different.
            "just_updated": just_updated.pop("version", ""),
        }

    @app.post("/api/update")
    def post_update() -> dict:
        if hosted:
            raise HTTPException(
                403, "A hosted copy is updated by redeploying it, not from inside."
            )
        return _apply_update()

    def _apply_update() -> dict:
        """Install the update and say how to restart. Does not restart itself.

        Deliberately: the window has to be able to tell him it worked before
        the process goes away, and the restart is the one part that depends on
        how the app was launched.
        """
        from .update import UpdateConfig, UpdateError, Untrusted, apply, restart_command

        try:
            version = apply(UpdateConfig.from_env())
        except Untrusted as exc:
            # A failed signature is not a glitch. Say so plainly and loudly
            # rather than offering a retry, which would just try again.
            raise HTTPException(409, str(exc)) from exc
        except UpdateError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {
            "ok": True,
            "version": version,
            "restartable": restart_command() is not None,
        }

    @app.post("/api/update/restart")
    def post_restart() -> dict:
        if hosted:
            raise HTTPException(403, "Not something a hosted copy does to itself.")
        return _restart()

    def _restart() -> dict:
        """Start a fresh copy and let this one go.

        The new process is started detached and this one exits a moment later,
        so there is no window in which neither is running.
        """
        from .update import restart_command

        command = restart_command()
        if command is None:
            raise HTTPException(
                409,
                "This copy was not started from the app icon, so it cannot restart "
                "itself. Quit it and open Podcast Editor again.",
            )
        threading.Thread(target=_relaunch, args=(command,), daemon=True).start()
        return {"ok": True}

    def _relaunch(command: list[str]) -> None:
        import subprocess

        time.sleep(0.4)                       # let the response reach the page
        subprocess.Popen(command, start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(0.6)
        os._exit(0)                           # uvicorn and pywebview both go

    @app.get("/api/projects/{name}/cost")
    def get_cost(name: str) -> dict:
        """What one AI pass over this episode would cost, per model."""
        session = store.session(name)
        if session.transcript is None:
            raise HTTPException(409, "no transcript yet")
        from .llm import estimate_usage

        s = settings()
        in_tokens, out_tokens = estimate_usage(
            session.transcript, s.llm, session.project.instructions
        )
        return {
            "input_tokens": in_tokens,
            "output_tokens": out_tokens,
            "models": [
                {
                    "id": m["id"],
                    "usd": in_tokens / 1e6 * m["usd_per_mtok_in"]
                    + out_tokens / 1e6 * m["usd_per_mtok_out"],
                }
                for m in MODELS
            ],
        }

    # -- jobs ------------------------------------------------------------

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str) -> dict:
        job = store.jobs.get(job_id)
        if job is None:
            raise HTTPException(404, "no such job")
        return job.to_dict()

    def start_job(kind: str, name: str, fn) -> Job:
        job = Job(id=uuid.uuid4().hex[:12], kind=kind, project=safe_name(name))
        store.jobs[job.id] = job

        def runner() -> None:
            try:
                fn(job)
                job.status = "done"
                job.progress = 1.0
            except Exception as exc:
                job.status = "error"
                job.message = friendly_error(exc)
                job.result["detail"] = str(exc)
                job.result["traceback"] = traceback.format_exc()

        threading.Thread(target=runner, daemon=True, name=f"podcut-{kind}").start()
        return job

    @app.post("/api/projects/{name}/transcribe")
    def start_transcribe(name: str, payload: dict | None = None) -> dict:
        """Write out the words, and label the voices.

        The speaker count comes in with the request rather than being worked
        out, because working it out is the part that goes wrong. On a real
        two-person interview the automatic pass found three voices; on a
        two-person test clip it found one. Asking is both more accurate and
        the one question the person editing can always answer. 0 still means
        work it out, for anyone who would rather it guessed.
        """
        n_speakers = speaker_count(payload)
        session = store.session(name)
        s = settings()
        diarize_cfg = replace(s.diarize, n_speakers=n_speakers)

        def work(job: Job) -> None:
            from .transcribe import transcribe_and_label

            started = time.monotonic()

            def progress(frac: float, msg: str) -> None:
                job.progress = frac * 0.9
                left = time_left(time.monotonic() - started, frac)
                job.message = f"{msg} \u2014 {left}" if left else msg

            transcript, note = transcribe_and_label(
                str(session.project.original_path), s.whisper, diarize_cfg, progress
            )
            transcript.save(session.project.transcript_path)

            job.message = "building the loudness envelope"
            job.progress = 0.92
            info = probe(session.project.original_path)
            Envelope.from_file(
                session.project.original_path, info.sample_rate, info.channels
            ).save(session.project.envelope_path)

            store.forget(name)
            voices = sorted({w.speaker for w in transcript.words if w.speaker})
            job.result = {
                "n_words": transcript.n_words,
                "duration": transcript.duration,
                "speakers": voices,
                "note": note,
            }
            job.message = f"{transcript.n_words} words"
            if voices:
                job.message += f", {len(voices)} voices"

        return start_job("transcribe", name, work).to_dict()

    @app.post("/api/projects/{name}/suggest")
    def start_suggest(name: str, payload: dict | None = None) -> dict:
        session = store.session(name)
        if session.transcript is None:
            raise HTTPException(409, "no transcript yet")
        s = settings()
        if not s.llm.api_key and not ant_signed_in():
            raise HTTPException(
                400, "No Anthropic key is saved yet. Add one in Settings."
            )
        instructions = str((payload or {}).get("instructions", "") or "")
        mode = str((payload or {}).get("mode", "regions") or "regions")
        from .llm import PASSES

        if mode not in PASSES:
            raise HTTPException(400, f"unknown pass {mode!r}")
        session.project.save_instructions(instructions)

        def work(job: Job) -> None:
            from .llm import propose_cuts

            def progress(frac: float, msg: str) -> None:
                job.progress = frac
                job.message = msg

            result = propose_cuts(
                session.transcript, instructions, s.llm, progress,
                speaker_names=session.project.speaker_names(), mode=mode,
            )
            session.history.replace_ai_cuts(
                result.cuts, session.transcript, mode=mode
            )
            session.save()
            session.project.save_rejections(result.rejections)
            job.result = {
                "n_cuts": len(result.cuts),
                "n_rejected": len(result.rejections),
                "rejections": [r.to_dict() for r in result.rejections[:20]],
                "input_tokens": result.input_tokens,
                "output_tokens": result.output_tokens,
            }
            job.result["mode"] = mode
            job.message = f"{len(result.cuts)} cuts proposed"

        return start_job("suggest", name, work).to_dict()

    @app.post("/api/projects/{name}/export")
    def start_export(name: str, payload: dict | None = None) -> dict:
        session = store.session(name)
        if session.transcript is None:
            raise HTTPException(409, "no transcript yet")
        s = settings()
        opts = payload or {}
        loudnorm = bool(opts.get("loudnorm", s.loudnorm))
        want_wav = bool(opts.get("wav", False))

        def work(job: Job) -> None:
            from .export import export_stream

            job.message = "planning the edit"
            job.progress = 0.05
            info = probe(session.project.original_path)
            sr = info.sample_rate
            _, regions, _ = plan_removals(
                session.history.edl.cuts, session.transcript, s.splice, session.envelope
            )
            # Only when something has actually been added. With no inserts
            # the renderer takes the single-source path it always took and
            # the output is unchanged, sample for sample.
            clips = None
            if any(i.enabled and i.length > 0 for i in session.history.edl.inserts):
                from . import timeline as tl

                clips, _skipped = tl.build(
                    session.transcript, session.history.edl, s.splice,
                    session.envelope,
                    episode_path=session.project.original_path,
                    media_dir=session.project.media_dir,
                )

            # Rendered straight into the encoder: nothing is decoded into
            # memory, and nothing lands on disk but the files he asked for.
            out = session.project.exports_dir / "episode.mp3"
            outputs = [out]
            if want_wav:
                outputs.append(out.with_suffix(".wav"))
            files = [p.name for p in outputs]

            job.message = "splicing and encoding"
            frames = export_stream(
                session.project.original_path, outputs, regions, s.splice,
                sample_rate=sr, channels=info.channels,
                mp3_bitrate_kbps=info.mp3_bitrate_kbps,
                loudnorm=loudnorm, target_lufs=s.target_lufs, clips=clips,
                progress=lambda f: setattr(job, "progress", 0.05 + 0.9 * f),
            )

            ok, _ = session.project.verify_original()
            job.result = {
                "files": files,
                "seconds": frames / sr,
                "original_unchanged": ok,
            }
            job.message = "done"

        return start_job("export", name, work).to_dict()

    @app.exception_handler(HTTPException)
    def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)

    return app
