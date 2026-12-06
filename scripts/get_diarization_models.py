#!/usr/bin/env python3
"""Fetch the two models that work out who is speaking. 36 MB, once.

    scripts/get_diarization_models.py            into ~/.cache/podcut/diarization
    scripts/get_diarization_models.py --into DIR  somewhere else
    scripts/get_diarization_models.py --check     just say whether they are there

Run by install.sh. Safe to run again: it skips files already present and
intact. Nothing here is required -- without these models the app works
exactly as before, only without speaker labels.

The files are release assets of sherpa-onnx, which redistributes the pyannote
segmentation model and a WeSpeaker embedding model as plain ONNX: no Hugging
Face account, no gated terms, no torch. Both are pinned by SHA-256 below, so a
changed or substituted download is refused rather than used.
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import ssl
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from podcut.diarize import (  # noqa: E402
    EMBEDDING_FILE,
    EMBEDDING_URL,
    SEGMENTATION_FILE,
    SEGMENTATION_URL,
    model_dir,
    model_paths,
)

#: Measured from the downloads this script pins. A mismatch is a hard failure:
#: these files run as part of the import, so "probably the right file" is not
#: good enough.
SHA256 = {
    SEGMENTATION_FILE: "220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079",
    EMBEDDING_FILE: "231fe146b6ee64ffc39042e9953a1640fa3bd28c043ff3fcf0ea619e3aacb7ae",
}


def trust() -> ssl.SSLContext | None:
    """Root certificates to verify the download against.

    A Python installed from python.org ships no root certificates of its own,
    so `urlopen` fails on any https URL until it is given some. certifi comes
    in with the app's own dependencies and carries the same bundle pip uses.
    """
    try:
        import certifi
    except ImportError:
        return None                     # the system store, where there is one
    return ssl.create_default_context(cafile=certifi.where())


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def intact(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size == 0:
        return False
    want = SHA256.get(path.name) or ""
    return digest(path) == want if want else True


def fetch(url: str, into: Path) -> Path:
    """Download to a file inside `into`, which must be a new empty directory."""
    name = url.rsplit("/", 1)[-1]
    out = into / name
    print(f"  downloading {name}…")
    with urllib.request.urlopen(url, timeout=120, context=trust()) as response:  # noqa: S310
        with out.open("wb") as fh:
            shutil.copyfileobj(response, fh)
    return out


def onnx_from_archive(archive: Path, into: Path) -> Path:
    """Pull the one model file out of a tar.bz2, ignoring everything else.

    The archive is untrusted input, so no member is allowed to choose where it
    lands: the one file wanted is read as a stream and written to a path this
    script picks.
    """
    with tarfile.open(archive, "r:bz2") as tar:
        wanted = [
            m for m in tar.getmembers()
            if m.isfile() and Path(m.name).name == "model.onnx"
        ]
        if len(wanted) != 1:
            raise SystemExit(
                f"expected one model.onnx in {archive.name}, found {len(wanted)}"
            )
        source = tar.extractfile(wanted[0])
        if source is None:
            raise SystemExit(f"could not read {wanted[0].name} from {archive.name}")
        out = into / "segmentation.onnx"
        with out.open("wb") as fh:
            shutil.copyfileobj(source, fh)
    return out


def install(url: str, target: Path, *, archive: bool) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="podcut-models-") as tmp:
        staging = Path(tmp)
        got = fetch(url, staging)
        if archive:
            got = onnx_from_archive(got, staging)
        want = SHA256.get(target.name) or ""
        have = digest(got)
        if want and have != want:
            raise SystemExit(
                f"  ✗ {target.name} does not match what this script expects.\n"
                f"    expected {want}\n    got      {have}\n"
                "    Refusing to install it."
            )
        if not want:
            print(f"  (no pinned hash for {target.name}; it is {have})")
        got.replace(target)
    print(f"  ✓ {target.name} — {target.stat().st_size / 1e6:.0f} MB")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--into", type=Path, default=None, help="where to put them")
    ap.add_argument("--check", action="store_true", help="only report")
    args = ap.parse_args()

    directory = args.into or model_dir()
    segmentation, embedding = model_paths(directory)

    if args.check:
        for path in (segmentation, embedding):
            print(f"{'ready  ' if intact(path) else 'missing'}  {path}")
        return 0 if all(intact(p) for p in (segmentation, embedding)) else 1

    print(f"Speaker models → {directory}")
    for url, path, archive in (
        (SEGMENTATION_URL, segmentation, True),
        (EMBEDDING_URL, embedding, False),
    ):
        if intact(path):
            print(f"  ✓ {path.name} — already there")
            continue
        install(url, path, archive=archive)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
