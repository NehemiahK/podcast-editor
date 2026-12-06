"""The lock file has to install on Linux as well as on the Mac.

`deploy/modal_app.py` builds its image with
`pip_install_from_requirements(requirements.lock)` -- deliberately the same
file the Mac install uses, so the hosted copy runs the same pinned versions
rather than a second set nobody checks.

That only works if the file is platform-neutral, and a lock file generated on
a Mac is not: `pip freeze` here emits pyobjc and pywebview with no markers,
and pyobjc-core does not merely fail to import on Linux, it refuses to
*build* -- "PyObjC requires macOS to build" -- which takes the whole image
down. That is how the first real deploy failed.

So these tests guard the property rather than the symptom: regenerate the
lock on a Mac without re-adding the markers and this fails here, in a
second, instead of six minutes into a remote image build.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from packaging.requirements import Requirement

LOCK = Path(__file__).resolve().parent.parent / "requirements.lock"

#: Mac-only, and known to break a Linux build rather than just go unused.
MAC_ONLY_PREFIXES = ("pyobjc", "pywebview")


def requirements() -> list[Requirement]:
    parsed = []
    for raw in LOCK.read_text().splitlines():
        line = raw.strip()
        if line and not line.startswith(("#", "-")):
            parsed.append(Requirement(line))
    return parsed


def test_every_line_parses():
    assert requirements()


def test_nothing_mac_only_is_offered_to_linux():
    offered = [
        str(r)
        for r in requirements()
        if r.name.lower().startswith(MAC_ONLY_PREFIXES)
        and (r.marker is None or r.marker.evaluate({"sys_platform": "linux"}))
    ]
    assert offered == [], (
        "These would be installed on Linux and break the Modal image build. "
        "Add `; sys_platform == 'darwin'` to each: " + ", ".join(offered)
    )


def test_the_mac_install_is_unchanged_by_the_markers():
    """Every pin must still apply on darwin -- the markers exclude, never add."""
    for r in requirements():
        assert r.marker is None or r.marker.evaluate({"sys_platform": "darwin"}), r


def test_the_window_packages_are_actually_marked():
    """The inverse of the Linux test: catches a marker that excludes everywhere."""
    found = [r for r in requirements() if r.name.lower().startswith(MAC_ONLY_PREFIXES)]
    assert found, "expected the window's packages to be pinned here"
    for r in found:
        assert r.marker is not None, f"{r.name} has no platform marker"


def test_what_linux_gets_is_enough_to_run_the_server():
    """A marker on the wrong line would quietly ship a broken container."""
    on_linux = {
        r.name.lower()
        for r in requirements()
        if r.marker is None or r.marker.evaluate({"sys_platform": "linux"})
    }
    for needed in ("fastapi", "uvicorn", "faster-whisper", "numpy", "anthropic"):
        assert needed in on_linux, f"{needed} would not be installed on Linux"


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_no_pin_is_ambiguous(platform):
    """Two pins of one package would make the resolve order-dependent."""
    names = [
        r.name.lower()
        for r in requirements()
        if r.marker is None or r.marker.evaluate({"sys_platform": platform})
    ]
    assert len(names) == len(set(names)), "a package is pinned twice"
