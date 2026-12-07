"""The .app's launcher script, which is generated shell and so can be wrong.

This exists because of a bug that shipped and that nothing else here would
have caught. make_mac_app.py wrote:

    export PODCUT_PROJECTS="${PODCUT_PROJECTS:-'/Users/x/Podcast Editor'}"

The path was passed through shlex.quote -- correct for a standalone word,
wrong inside a double-quoted ${...:-...}, where the quotes stop being
syntax and become two characters of the value. So PODCUT_PROJECTS came out
as "'/Users/x/Podcast Editor'", the app treated it as a relative path, and
it died with:

    OSError: [Errno 30] Read-only file system: "'"

trying to make a directory named `'` at the root of the disk.

It failed only when launched by double-clicking, because `open` starts an
app with the working directory at /. From a terminal the relative path
resolved somewhere harmless and the app came up fine. `podcut doctor` passed
too -- it never goes near the launcher -- so the installer said "ready"
about an app that could not start.

The lesson these tests encode: run the generated script, do not read it.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

needs_macos = pytest.mark.skipif(
    sys.platform != "darwin", reason="builds a Mac .app bundle"
)


def build_app(into: Path, projects: Path, name: str = "Podcast Editor") -> Path:
    subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "make_mac_app.py"),
         "--name", name, "--projects", str(projects), "--into", str(into)],
        check=True, capture_output=True, text=True,
    )
    return into / f"{name}.app"


def environment_of(launcher: Path, cwd: str = "/") -> dict[str, str]:
    """Run the launcher's setup for real, stopping before it execs the app.

    Reading the script with a regex would have accepted the broken version:
    the characters were all present and in the right order. Only the shell
    can say what they mean.
    """
    lines = launcher.read_text().splitlines()
    setup = [ln for ln in lines if not ln.startswith("exec ")]
    setup.append('printf "%s\\n" "PODCUT_PROJECTS=$PODCUT_PROJECTS"')
    setup.append('printf "%s\\n" "PYTHONPATH=$PYTHONPATH"')
    setup.append('printf "%s\\n" "PYTHONHOME=$PYTHONHOME"')
    done = subprocess.run(
        ["bash", "-c", "\n".join(setup)],
        capture_output=True, text=True, cwd=cwd,
        env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home())},
    )
    assert done.returncode == 0, done.stderr
    out = {}
    for line in done.stdout.splitlines():
        key, _, value = line.partition("=")
        out[key] = value
    return out


@needs_macos
def test_the_projects_path_survives_a_space_in_it(tmp_path):
    projects = tmp_path / "Podcast Editor"
    app = build_app(tmp_path / "out", projects)
    env = environment_of(app / "Contents" / "MacOS" / "launch")
    assert env["PODCUT_PROJECTS"] == str(projects)


@needs_macos
def test_the_projects_path_carries_no_stray_quotes(tmp_path):
    """The actual bug, named: quote characters inside the value."""
    app = build_app(tmp_path / "out", tmp_path / "Podcast Editor")
    value = environment_of(app / "Contents" / "MacOS" / "launch")["PODCUT_PROJECTS"]
    assert "'" not in value and '"' not in value, value


@needs_macos
def test_the_projects_path_is_absolute_from_any_directory(tmp_path):
    """`open` starts an app at /, which is where the old bug turned fatal."""
    projects = tmp_path / "Podcast Editor"
    app = build_app(tmp_path / "out", projects)
    launcher = app / "Contents" / "MacOS" / "launch"
    for cwd in ("/", "/tmp", str(Path.home())):
        value = environment_of(launcher, cwd=cwd)["PODCUT_PROJECTS"]
        assert Path(value).is_absolute(), (cwd, value)
        assert value == str(projects), (cwd, value)


@needs_macos
def test_an_existing_projects_setting_still_wins(tmp_path):
    """The `:-` is there so PODCUT_PROJECTS can be overridden; prove it can."""
    app = build_app(tmp_path / "out", tmp_path / "Podcast Editor")
    launcher = app / "Contents" / "MacOS" / "launch"
    lines = [ln for ln in launcher.read_text().splitlines() if not ln.startswith("exec ")]
    lines.append('printf "%s\\n" "$PODCUT_PROJECTS"')
    done = subprocess.run(
        ["bash", "-c", "\n".join(lines)],
        capture_output=True, text=True, cwd="/",
        env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home()),
             "PODCUT_PROJECTS": "/somewhere/else"},
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "/somewhere/else"


@needs_macos
def test_the_python_paths_are_set_and_unquoted(tmp_path):
    """Same class of bug, the other two variables the app cannot start without."""
    app = build_app(tmp_path / "out", tmp_path / "Podcast Editor")
    env = environment_of(app / "Contents" / "MacOS" / "launch")
    for key in ("PYTHONPATH", "PYTHONHOME"):
        assert env[key], f"{key} is empty"
        assert "'" not in env[key] and '"' not in env[key], (key, env[key])
    for part in env["PYTHONPATH"].split(":"):
        assert Path(part).is_absolute(), part
