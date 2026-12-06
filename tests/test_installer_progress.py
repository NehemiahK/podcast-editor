"""The GUI installer: the progress protocol, and the applet that reads it.

`install.sh` is the installer. The applet in scripts/installer exists only
so that someone who did not ask for a terminal does not get one -- it
launches the script and draws a native progress window from the markers the
script writes.

Two things here are worth guarding, and neither is caught by running the
thing once:

1. **The protocol has two ends.** install.sh writes `STEP|n|name`; the
   applet parses it. Change the shape on one side and the other silently
   shows a bar that never moves. The step count is the same story.

2. **AppleScript fails at runtime, inside a GUI.** The first version of the
   applet used `rest` as a variable name, which is a reserved term. It
   compiled fine and then died on the first step with "-10006" in a dialog
   nobody was watching -- while the install carried on underneath, so the
   progress file still filled up and the thing looked like it worked. That
   is why the parsing lives in handlers these tests can call, and why there
   is a reserved-word lint below.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
INSTALL_SH = ROOT / "install.sh"
APPLESCRIPT = ROOT / "scripts" / "installer" / "installer.applescript"

needs_macos = pytest.mark.skipif(
    sys.platform != "darwin" or not shutil.which("osacompile"),
    reason="osacompile/osascript are macOS only",
)


# ----------------------------------------------------- the script's own end


def install_sh() -> str:
    return INSTALL_SH.read_text()


def headings() -> list[int]:
    return [int(n) for n in re.findall(r'bold "(\d+)\.', install_sh())]


def test_the_declared_step_total_matches_the_headings_present():
    """TOTAL_STEPS is the highest heading number, and the applet sizes its
    bar from it. Add a step without updating it and the bar stops short."""
    declared = re.search(r"^TOTAL_STEPS=(\d+)", install_sh(), re.M)
    assert declared, "TOTAL_STEPS is not set in install.sh"
    assert int(declared.group(1)) == max(headings())


def test_the_headings_are_contiguous_from_zero():
    """A gap would make the bar jump; a duplicate would make it go back."""
    assert headings() == list(range(len(headings())))


def test_progress_is_silent_unless_asked_for():
    """Someone running this in a terminal must not see protocol noise, and
    an unwritable path must not take the install down with it."""
    body = install_sh()
    assert 'PODCUT_PROGRESS_FILE:-}" ] || return 0' in body
    assert "|| true" in body, "a failed write to the progress file must not abort"


def test_failure_is_reported_to_the_watcher():
    """Without this the applet waits forever on an install that already died."""
    assert re.search(r"^die\(\)\s*\{\s*\n\s*say \"FAIL\|", install_sh(), re.M)


def test_completion_names_the_app_so_the_applet_can_offer_to_open_it():
    assert 'say "DONE|$APP_NAME"' in install_sh()


# -------------------------------------------------------- the applet's end


@pytest.fixture(scope="module")
def compiled(tmp_path_factory) -> Path:
    """Compiling is also the test that the AppleScript parses at all."""
    out = tmp_path_factory.mktemp("applet") / "installer.scpt"
    subprocess.run(
        ["osacompile", "-o", str(out), str(APPLESCRIPT)],
        check=True, capture_output=True,
    )
    return out


def call(compiled: Path, expression: str) -> str:
    result = subprocess.run(
        ["osascript",
         "-e", f'set s to load script (POSIX file "{compiled}")',
         "-e", f"tell s to {expression}"],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@needs_macos
def test_the_applescript_compiles(compiled):
    assert compiled.exists()


@needs_macos
@pytest.mark.parametrize(
    "line,number,name",
    [
        ("STEP|0|Making room for it", "0", "Making room for it"),
        ("STEP|4|The models", "4", "The models"),
        ("STEP|6|Checking it all works", "6", "Checking it all works"),
        # A step name containing a bar must not be truncated at it.
        ("STEP|2|ffmpeg (reads|writes audio)", "2", "ffmpeg (reads|writes audio)"),
    ],
)
def test_parse_step(compiled, line, number, name):
    assert call(compiled, f'parseStep("{line}")') == f"{number}, {name}"


@needs_macos
@pytest.mark.parametrize(
    "line,expected",
    [
        ("TOTAL|6", "6"),
        ("INFO|installing, this is the slow part", "installing, this is the slow part"),
        ("FAIL|Could not download Python.", "Could not download Python."),
        ("DONE|Podcast Editor", "Podcast Editor"),
        ("NOBAR", ""),      # malformed: must not raise
        ("TRAILING|", ""),  # nothing after the bar: must not raise
    ],
)
def test_marker_value(compiled, line, expected):
    assert call(compiled, f'markerValue("{line}")') == expected


@needs_macos
def test_every_real_heading_parses(compiled):
    """The two ends, checked against each other rather than separately."""
    for number, name in re.findall(r'bold "(\d+)\. ([^"]*)"', install_sh()):
        got = call(compiled, f'parseStep("STEP|{number}|{name}")')
        assert got == f"{number}, {name}"


# ------------------------------------------------------------------ the lint

#: Reserved AppleScript terms that read like ordinary variable names. Using
#: one compiles and then fails at runtime, which in an applet means a dialog
#: nobody sees. `rest` is here because it actually happened.
RESERVED = {
    "rest", "text", "item", "items", "name", "count", "length", "result",
    "time", "date", "string", "list", "record", "first", "second", "last",
    "front", "back", "middle", "beginning", "end", "it", "me", "my", "its",
    "error", "id", "version", "class", "index", "contents", "value",
    "character", "characters", "word", "words", "paragraph", "paragraphs",
    "line", "lines", "every", "some", "reference", "script", "property",
}


def test_no_reserved_word_is_used_as_a_variable():
    offenders = sorted(
        {
            name
            for name in re.findall(r"^\s*set (\w+) to ", APPLESCRIPT.read_text(), re.M)
            if name.lower() in RESERVED
        }
    )
    assert offenders == [], (
        "These are reserved AppleScript terms and will fail at runtime inside "
        "the applet, where the error goes to a dialog nobody reads: "
        + ", ".join(offenders)
    )
