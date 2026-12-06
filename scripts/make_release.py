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
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from podcut import __version__  # noqa: E402

#: Everything a fresh Mac needs, and nothing that belongs to this one.
CONTENTS = [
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
EXECUTABLE = {"install.sh"}

#: Built fresh for every release rather than committed, so it can never be
#: stale against the AppleScript it came from. This is what he double-clicks.
INSTALLER_APP_NAME = "Install Podcast Editor"

READ_ME_FIRST = """\
Podcast Editor
==============

Setting it up takes two steps, and the first one looks like it fails.
That is normal. Read this first and it will make sense.


STEP 1 -- double-click

    Install Podcast Editor

macOS will probably refuse, and say something like "Apple could not verify
that this app is free of malware". Nothing is wrong, and nothing is broken.
It says that about anything that did not come from the App Store.


STEP 2 -- tell it to go ahead

Open System Settings. Click "Privacy & Security" in the list on the left,
then scroll right down to the bottom. There will be a line saying Install
Podcast Editor was blocked, and next to it a button: Open Anyway.

Click Open Anyway, confirm, and type your Mac password if it asks for it.

Do step 1 before step 2. The Open Anyway button only shows up for about an
hour after something was blocked, so if you cannot find it, double-click
the installer again and then look.

On an older Mac you may not need any of this. Try right-clicking the
installer and choosing Open -- if that works, you are done with this part.


THEN IT DOES THE REST ON ITS OWN

A window appears showing what it is doing. It takes about ten minutes, needs
an internet connection, and will not ask you anything. It brings its own
copy of Python and does not touch anything else on your Mac.

When it says it is ready, that is it. You can throw this folder away.

Open "Podcast Editor" from Spotlight: hold Command, press the space bar,
type the name, press Return. Or open your Applications folder and drag it
onto the Dock so it is always there.


GUIDE.md is how to use it. README.md is for whoever looks after it.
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
    # Honour the bit the file actually carries, and keep the name list as a
    # floor for anything that lost its bit in transit. The on-disk check is
    # what gets `Contents/MacOS/applet` out alive: it is buried inside the
    # bundle, its name is nothing special, and an .app whose one executable
    # arrives at 0644 does not open -- it bounces in the Dock, silently.
    executable = bool(source.stat().st_mode & 0o111) or source.name in EXECUTABLE
    info.external_attr = (0o755 if executable else 0o644) << 16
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

    # Build the applet into a scratch directory: it is a release artifact,
    # and leaving a .app lying in the project is how a stale one gets
    # shipped. Imported here so the rest of the script still runs on a
    # machine without osacompile.
    staging = tempfile.mkdtemp(prefix="podcut-release-")
    sys.path.insert(0, str(ROOT / "scripts"))
    from make_installer_app import build as build_installer  # noqa: E402

    installer_app = build_installer(INSTALLER_APP_NAME, Path(staging))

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

        for path in sorted(installer_app.rglob("*")):
            if path.is_file():
                inside = path.relative_to(installer_app.parent)
                total += add(zf, path, f"{top}/{inside}")
                files += 1

    shutil.rmtree(staging, ignore_errors=True)

    size = target.stat().st_size
    print(f"{target}")
    print(f"  {files} files, {total / 1e6:.1f} MB of source -> "
          f"{size / 1e6:.1f} MB zipped")
    print("  the models download during setup, which is why this is small")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
