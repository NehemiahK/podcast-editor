#!/usr/bin/env python3
"""Build the zip to send someone, with a double-clickable installer inside.

    scripts/make_release.py                 -> dist/PodcastEditor-0.1.0.zip
    scripts/make_release.py --out ~/Desktop

What goes in is listed, not filtered. A release built by excluding things is
one forgotten rule away from shipping an episode, an API key or someone's
transcript, so this copies the handful of paths it knows about and nothing
else. If a new file belongs in a release, it has to be added here on purpose.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from podcut import __version__  # noqa: E402

#: Everything a fresh Mac needs, and nothing that belongs to this one.
CONTENTS = [
    "Install Podcast Editor.command",
    "install.sh",
    "GUIDE.md",
    "GUIDE-WEB.md",
    "README.md",
    "pyproject.toml",
    "requirements.lock",
    ".env.example",
    "podcut",
    "scripts",
    "tests",
    "deploy",
]

#: Working files that live inside the folders above.
JUNK = {"__pycache__", ".pytest_cache", ".DS_Store", ".ipynb_checkpoints"}

#: Kept executable inside the zip. Unix permissions survive a zip only if
#: they are written deliberately, and an installer that arrives without its
#: executable bit cannot be double-clicked -- which is the whole point.
EXECUTABLE = {"Install Podcast Editor.command", "install.sh"}

READ_ME_FIRST = """\
Podcast Editor
==============

To set it up: double-click

    Install Podcast Editor

If macOS says it "cannot be opened because it is from an unidentified
developer", or nothing happens at all:

    Right-click it (or Control-click), choose Open, then click Open again.

You only have to do that once, and only because this was downloaded rather
than bought from the App Store.

Setup takes about ten minutes and needs an internet connection. There is
nothing to install first and nothing to type -- it brings everything it needs,
including its own copy of Python. It does not touch anything else on your Mac.

When it finishes you can delete this folder. The app installs itself properly.

Once it finishes, open "Podcast Editor" from Spotlight -- press Command-Space,
type the name, press Return.

GUIDE.md is how to use it. README.md is for whoever maintains it.
"""


def wanted(path: Path) -> bool:
    return not any(part in JUNK for part in path.parts)


#: A 64-character hex line on its own is what an Ed25519 private key looks
#: like on disk. The signing key is supposed to live outside the project
#: entirely, so finding one inside it means something has gone wrong -- and
#: shipping it would hand everyone who downloads this the ability to publish
#: updates to every install. The allow-list copies whole directories, so this
#: is the backstop for a key that ends up inside one of them.
KEY_SHAPED = re.compile(r"^[0-9a-fA-F]{64}$")


def looks_like_a_private_key(path: Path) -> bool:
    if path.suffix in (".py", ".md", ".toml", ".lock", ".json", ".txt"):
        return False
    try:
        text = path.read_text(encoding="utf-8").strip()
    except (UnicodeDecodeError, OSError):
        return False
    return bool(KEY_SHAPED.match(text))


def add(zf: zipfile.ZipFile, source: Path, arcname: str) -> int:
    info = zipfile.ZipInfo.from_file(source, arcname)
    info.compress_type = zipfile.ZIP_DEFLATED
    mode = 0o755 if source.name in EXECUTABLE else 0o644
    info.external_attr = mode << 16
    zf.writestr(info, source.read_bytes())
    return source.stat().st_size


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=ROOT / "dist")
    ap.add_argument("--name", default=f"PodcastEditor-{__version__}")
    args = ap.parse_args()

    missing = [name for name in CONTENTS if not (ROOT / name).exists()]
    if missing:
        raise SystemExit(f"not in the project: {', '.join(missing)}")

    for name in CONTENTS:
        source = ROOT / name
        candidates = [source] if source.is_file() else sorted(source.rglob("*"))
        for path in candidates:
            if path.is_file() and looks_like_a_private_key(path):
                raise SystemExit(
                    f"{path.relative_to(ROOT)} looks like a signing key. Move it out "
                    "of the project before building a release -- shipping it would "
                    "let anyone publish updates to every install."
                )

    args.out.mkdir(parents=True, exist_ok=True)
    target = args.out / f"{args.name}.zip"
    top = args.name
    total = files = 0

    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        # writestr with a bare name leaves the mode at 0600, which would
        # arrive as a file only its owner can read.
        note = zipfile.ZipInfo(f"{top}/READ ME FIRST.txt", (2026, 1, 1, 0, 0, 0))
        note.compress_type = zipfile.ZIP_DEFLATED
        note.external_attr = 0o644 << 16
        zf.writestr(note, READ_ME_FIRST)
        for name in CONTENTS:
            source = ROOT / name
            if source.is_file():
                total += add(zf, source, f"{top}/{name}")
                files += 1
                continue
            for path in sorted(source.rglob("*")):
                if path.is_file() and wanted(path.relative_to(ROOT)):
                    total += add(zf, path, f"{top}/{path.relative_to(ROOT)}")
                    files += 1

    size = target.stat().st_size
    print(f"{target}")
    print(f"  {files} files, {total / 1e6:.1f} MB of source -> "
          f"{size / 1e6:.1f} MB zipped")
    print("  the models download during setup, which is why this is small")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
