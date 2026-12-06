#!/usr/bin/env python3
"""Build the double-clickable setup app from installer.applescript.

    python scripts/make_installer_app.py [--name "Set Up Podcast Editor"]

Why this exists: `install.sh` works perfectly and shows a terminal full of
scrolling text, which is the wrong first impression for someone who did not
ask for a terminal. This wraps it in an AppleScript applet, whose `progress`
properties draw a real native progress window.

AppleScript specifically, and not something nicer, because of *when* it
runs. At that point the Mac may have no suitable Python and certainly has
none of the app's packages -- so every GUI toolkit worth using is
unavailable. osacompile is already on every Mac and needs nothing.

What this does NOT fix, and cannot: macOS still refuses to open a
downloaded app that is not notarised, so the first open needs a right-click
and Open. Only an Apple Developer ID removes that, and it costs money.
GUIDE.md says how to walk somebody through it.
"""

from __future__ import annotations

import argparse
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "scripts" / "installer" / "installer.applescript"


def build(name: str, into: Path, icon: Path | None = None) -> Path:
    if not SOURCE.is_file():
        raise SystemExit(f"missing {SOURCE}")

    target = into / f"{name}.app"
    # osacompile refuses to write over an existing bundle, and leaving a
    # half-replaced one behind would be worse than failing.
    if target.exists():
        shutil.rmtree(target)

    subprocess.run(
        ["osacompile", "-o", str(target), str(SOURCE)],
        check=True,
        capture_output=True,
    )

    contents = target / "Contents"
    info_path = contents / "Info.plist"
    info = plistlib.loads(info_path.read_bytes())
    info.update(
        {
            "CFBundleName": name,
            "CFBundleDisplayName": name,
            "CFBundleIdentifier": "com.podcut.setup",
            # Shown in the progress window's title bar.
            "CFBundleShortVersionString": "1.0",
            # The applet must be able to put a window up and own the screen
            # while it works, so it is deliberately not an agent.
            "LSUIElement": False,
            "LSMinimumSystemVersion": "11.0",
            "NSHighResolutionCapable": True,
        }
    )
    info_path.write_bytes(plistlib.dumps(info))

    if icon is not None:
        icon = icon.expanduser().resolve()
        if not icon.is_file():
            raise SystemExit(f"no icon at {icon}")
        shutil.copy2(icon, contents / "Resources" / "applet.icns")

    # Ad-hoc, same as the editor's bundle. It does not satisfy Gatekeeper --
    # nothing short of notarisation does -- but an unsigned bundle whose
    # Info.plist was edited after compiling can fail to launch at all, and
    # re-signing settles that.
    subprocess.run(
        ["codesign", "--force", "--sign", "-", str(target)],
        check=True,
        capture_output=True,
    )
    return target


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--name", default="Set Up Podcast Editor")
    ap.add_argument("--into", type=Path, default=ROOT)
    ap.add_argument("--icon", type=Path, help="an .icns file, optional")
    args = ap.parse_args()

    built = build(args.name, args.into.expanduser().resolve(), args.icon)
    print(f"Built {built}")
    print("It has to stay next to install.sh; it runs the script beside it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
