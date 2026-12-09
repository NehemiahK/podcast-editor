#!/usr/bin/env python3
"""Build "Podcast Editor.app" so the thing can be double-clicked.

This is not a frozen, redistributable bundle. It is a thin .app that runs the
code from the virtual environment you installed into, which is all that is
needed for one person on one Mac:

  * a real name in the Dock and the menu bar, not "Python"
  * no Terminal window
  * it lives in ~/Applications, so Spotlight finds it

Rebuild it after moving the project or recreating the virtual environment.

    python scripts/make_mac_app.py [--name "Podcast Editor"] [--icon art.icns]

Why it copies a Python binary
-----------------------------
macOS decides which app a process belongs to from where its executable sits.
A launcher that runs the system's own Python hands the Dock icon and the menu
bar back to "Python", and LaunchServices treats the app as having quit. So the
bundle gets its own copy of the framework's Python stub under Contents/MacOS,
re-signed ad hoc (copying breaks the original signature, and macOS kills an
unsigned copy outright). The copy is about 150 KB; the interpreter and the
packages are still the ones in the virtual environment.
"""

from __future__ import annotations

import argparse
import os
import plistlib
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from podcut import __version__

LAUNCHER = """#!/bin/bash
# Written by scripts/make_mac_app.py. Edit that script, not this file.
here="$(cd "$(dirname "$0")" && pwd)"
export PYTHONHOME={home}
export PYTHONPATH={paths}
# Via an intermediate variable, not inline in the ${{...:-...}}. A quoted
# value inside a double-quoted expansion keeps its quotes as part of the
# value, so the inline form set PODCUT_PROJECTS to "'/Users/...'" -- quotes
# and all -- and the app died trying to mkdir a directory named "'" at the
# filesystem root. It failed only under `open`, where the working directory
# is /, and never in a terminal, where the relative path happened to work.
podcut_projects_default={projects}
export PODCUT_PROJECTS="${{PODCUT_PROJECTS:-$podcut_projects_default}}"
# Optional: an .env next to the project, for ANTHROPIC_API_KEY and the like.
if [ -f {env_file} ]; then set -a; . {env_file}; set +a; fi
exec "$here/{binary}" "$here/../Resources/main.py" "$@"
"""

MAIN = '''"""Entry point for the .app bundle. Written by scripts/make_mac_app.py."""

import sys

from podcut.app import main

sys.exit(main(sys.argv[1:]))
'''


def gui_python(base_prefix: Path) -> Path:
    """The framework's Python.app stub, which is the one allowed to open windows."""
    candidate = base_prefix / "Resources" / "Python.app" / "Contents" / "MacOS" / "Python"
    if candidate.is_file():
        return candidate
    fallback = Path(getattr(sys, "_base_executable", sys.executable))
    if fallback.is_file():
        return fallback
    raise SystemExit(f"could not find a Python binary to copy (looked in {candidate})")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--name", default="Podcast Editor")
    ap.add_argument("--icon", type=Path, help="an .icns file, optional")
    ap.add_argument("--into", type=Path, default=Path.home() / "Applications")
    ap.add_argument(
        "--projects", type=Path, default=Path.home() / "Podcast Editor",
        help="where episodes are kept",
    )
    args = ap.parse_args(argv)

    if sys.platform != "darwin":
        print("This builds a Mac .app; there is nothing to do here.", file=sys.stderr)
        return 1

    try:
        import podcut.app
        import webview  # noqa: F401
    except ImportError as exc:
        print(
            f"Run this with the Python you installed into ({exc.name} is missing):\n"
            f'    pip install -e ".[app]"\n'
            f"    {sys.executable} scripts/make_mac_app.py",
            file=sys.stderr,
        )
        return 1

    # Both the virtual environment's packages and wherever `podcut` itself
    # resolves from: an editable install lives outside site-packages, behind a
    # .pth file that PYTHONPATH alone does not process.
    site = Path(sysconfig.get_paths()["purelib"])
    package_root = Path(podcut.app.__file__).resolve().parent.parent
    paths = [site] + ([package_root] if package_root != site else [])
    stub = gui_python(Path(sys.base_prefix))

    bundle = args.into.expanduser() / f"{args.name}.app"
    contents = bundle / "Contents"
    macos, resources = contents / "MacOS", contents / "Resources"
    if bundle.exists():
        shutil.rmtree(bundle)
    macos.mkdir(parents=True)
    resources.mkdir(parents=True)

    binary = "python-gui"
    shutil.copy2(stub, macos / binary)
    os.chmod(macos / binary, 0o755)

    info: dict[str, object] = {
        "CFBundleName": args.name,
        "CFBundleDisplayName": args.name,
        "CFBundleExecutable": "launch",
        "CFBundleIdentifier": "com.podcut.editor",
        # Taken from the package, not hard-coded: a frozen string here spent
        # four releases telling Finder's Get Info that this was version 0.1.0.
        "CFBundleVersion": __version__,
        "CFBundleShortVersionString": __version__,
        "CFBundlePackageType": "APPL",
        "LSMinimumSystemVersion": "12.0",
        "NSHighResolutionCapable": True,
        "LSUIElement": False,
    }
    if args.icon:
        icon = Path(args.icon).expanduser().resolve()
        if not icon.is_file():
            print(f"no icon at {icon}", file=sys.stderr)
            return 1
        shutil.copy2(icon, resources / "app.icns")
        info["CFBundleIconFile"] = "app.icns"
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))

    (resources / "main.py").write_text(MAIN, encoding="utf-8")

    project_root = Path(__file__).resolve().parent.parent
    launcher = macos / "launch"
    launcher.write_text(
        LAUNCHER.format(
            home=shell_quote(sys.base_prefix),
            paths=shell_quote(os.pathsep.join(str(p) for p in paths)),
            projects=shell_quote(args.projects.expanduser()),
            env_file=shell_quote(project_root / ".env"),
            binary=binary,
        ),
        encoding="utf-8",
    )
    os.chmod(launcher, 0o755)

    # Copying breaks the stub's signature and macOS kills an unsigned copy, so
    # sign the binary first and then the bundle around it.
    for target in (macos / binary, bundle):
        done = subprocess.run(
            ["codesign", "--force", "--sign", "-", str(target)],
            capture_output=True, text=True,
        )
        if done.returncode != 0:
            print(f"warning: could not sign {target.name}: {done.stderr.strip()}",
                  file=sys.stderr)

    print(f"Built {bundle}")
    print(f"Episodes will live in {args.projects.expanduser()}")
    print("Open it from Spotlight, or drag it onto the Dock.")
    return 0


def shell_quote(value) -> str:
    import shlex

    return shlex.quote(str(value))


if __name__ == "__main__":
    raise SystemExit(main())
