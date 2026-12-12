"""One folder per episode. The original audio goes in and is never touched again.

    my-episode/
      original.mp3        copy of the source, read-only from here on
      project.json        metadata + sha256 of the original
      transcript.json     immutable after transcription
      edl.json            the edits; the only file that changes
      rejections.json     every cut the validator refused, with the reason
      exports/            rendered output
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .edl import EDL
from .transcript import Transcript


def sha256_file(path: str | Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


@dataclass
class Project:
    root: Path

    # -- paths -----------------------------------------------------------

    @property
    def meta_path(self) -> Path:
        return self.root / "project.json"

    @property
    def transcript_path(self) -> Path:
        return self.root / "transcript.json"

    @property
    def edl_path(self) -> Path:
        return self.root / "edl.json"

    @property
    def rejections_path(self) -> Path:
        return self.root / "rejections.json"

    @property
    def exports_dir(self) -> Path:
        return self.root / "exports"

    @property
    def instructions_path(self) -> Path:
        return self.root / "instructions.txt"

    @property
    def envelope_path(self) -> Path:
        return self.root / "envelope.npz"

    @property
    def speakers_path(self) -> Path:
        return self.root / "speakers.json"

    @property
    def media_dir(self) -> Path:
        """Audio added to the episode: intros, ads, outros.

        Kept inside the project, like the original, so the folder stays the
        whole episode. An insert that pointed at a file somewhere else on the
        disk would break the first time that file was moved or tidied away,
        and the episode would be quietly missing a minute with nothing to
        say why.
        """
        return self.root / "media"

    def add_media(self, source: str | Path, name: str | None = None) -> Path:
        """Copy an audio file in and make it read-only. Returns its path."""
        import re
        import shutil

        src = Path(source).expanduser().resolve()
        if not src.is_file():
            raise FileNotFoundError(src)
        self.media_dir.mkdir(parents=True, exist_ok=True)

        stem = re.sub(r"[^A-Za-z0-9._-]", "_", (name or src.stem)).strip("._") or "audio"
        suffix = src.suffix.lower()
        target = self.media_dir / f"{stem}{suffix}"
        n = 2
        while target.exists():
            target = self.media_dir / f"{stem}-{n}{suffix}"
            n += 1
        shutil.copy2(src, target)
        # Read-only, the same promise the original recording gets. Nothing in
        # this app ever writes to a recording; an added one is no different.
        target.chmod(0o444)
        return target

    # -- lifecycle -------------------------------------------------------

    @classmethod
    def create(cls, audio_path: str | Path, root: str | Path) -> "Project":
        audio_path = Path(audio_path).expanduser().resolve()
        if not audio_path.is_file():
            raise FileNotFoundError(audio_path)

        root = Path(root).expanduser().resolve()
        root.mkdir(parents=True, exist_ok=True)
        project = cls(root)
        project.exports_dir.mkdir(exist_ok=True)

        original = root / f"original{audio_path.suffix.lower()}"
        if not original.exists():
            shutil.copy2(audio_path, original)
            # Make it read-only. Belt and braces for "the original file is
            # byte-identical after any number of edits".
            os.chmod(original, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)

        project.meta_path.write_text(
            json.dumps(
                {
                    "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "source_path": str(audio_path),
                    "original": original.name,
                    "original_sha256": sha256_file(original),
                },
                indent=1,
            ),
            encoding="utf-8",
        )
        return project

    @classmethod
    def open(cls, root: str | Path) -> "Project":
        root = Path(root).expanduser().resolve()
        project = cls(root)
        if not project.meta_path.exists():
            raise FileNotFoundError(f"{root} is not a podcut project (no project.json)")
        return project

    # -- contents --------------------------------------------------------

    @property
    def meta(self) -> dict:
        return json.loads(self.meta_path.read_text(encoding="utf-8"))

    @property
    def original_path(self) -> Path:
        return self.root / self.meta["original"]

    def verify_original(self) -> tuple[bool, str]:
        """Re-hash the original and compare with the hash taken at ingest."""
        recorded = self.meta["original_sha256"]
        actual = sha256_file(self.original_path)
        if recorded == actual:
            return True, actual
        return False, actual

    def load_transcript(self) -> Transcript:
        if not self.transcript_path.exists():
            raise FileNotFoundError(
                f"{self.root.name} has no transcript yet. Run: podcut transcribe {self.root}"
            )
        return Transcript.load(self.transcript_path)

    def load_edl(self) -> EDL:
        return EDL.load(self.edl_path)

    def save_edl(self, edl: EDL) -> None:
        edl.save(self.edl_path)

    def save_rejections(self, rejections: list) -> None:
        self.rejections_path.write_text(
            json.dumps([r.to_dict() for r in rejections], ensure_ascii=False, indent=1),
            encoding="utf-8",
        )

    def load_envelope(self):
        """The cached RMS envelope, or None if it has not been built yet.

        Without it the edit plan still works -- cut points are only clamped,
        not snapped -- so a missing envelope degrades quality rather than
        breaking anything.
        """
        if not self.envelope_path.exists():
            return None
        from .envelope import Envelope

        try:
            return Envelope.load(self.envelope_path)
        except Exception:
            return None

    @property
    def instructions(self) -> str:
        if self.instructions_path.exists():
            return self.instructions_path.read_text(encoding="utf-8")
        return ""

    def save_instructions(self, text: str) -> None:
        self.instructions_path.write_text(text, encoding="utf-8")

    # -- speaker names ---------------------------------------------------
    #
    # Kept beside the transcript rather than inside it, because the transcript
    # is immutable after transcription and renaming a speaker must not mean
    # rewriting it. Keyed by position ("1" is whoever talks most), so a rename
    # survives re-transcribing the same episode.

    def speaker_names(self) -> dict[str, str]:
        if not self.speakers_path.exists():
            return {}
        try:
            data = json.loads(self.speakers_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {
            str(k): str(v).strip()
            for k, v in data.items()
            if str(v).strip()
        }

    def voice_count(self) -> int:
        """How many voices he has said are in this episode; 0 = work it out.

        Kept in project.json rather than in the transcript, so re-transcribing
        does not lose it and so re-labelling can read it back without
        reparsing the words.
        """
        try:
            value = int(self.meta.get("n_speakers", 0) or 0)
        except (TypeError, ValueError):
            return 0
        return value if value > 0 else 0

    def save_voice_count(self, n: int) -> None:
        meta = self.meta
        n = max(0, int(n))
        if n:
            meta["n_speakers"] = n
        else:
            meta.pop("n_speakers", None)
        self.meta_path.write_text(
            json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8"
        )

    def save_speaker_names(self, names: dict[str, str]) -> None:
        cleaned = {str(k): str(v).strip() for k, v in (names or {}).items()
                   if str(v).strip()}
        self.speakers_path.write_text(
            json.dumps(cleaned, ensure_ascii=False, indent=1), encoding="utf-8"
        )
