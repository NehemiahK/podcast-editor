#!/usr/bin/env python3
"""Turn a passphrase into the hash a hosted deployment checks against.

    scripts/set_passphrase.py

It asks for the passphrase without echoing it, prints the hash, and never
writes either to disk. The passphrase itself is not stored anywhere -- only
its scrypt hash, so reading the deployment's secrets later does not hand
anyone the passphrase.

Put the printed line in the deployment's secret store:

    modal secret create podcast-editor PODCUT_PASSPHRASE_HASH='scrypt$...'

Changing it signs every existing session out, which is what you want the day
you think somebody else has it.
"""

from __future__ import annotations

import getpass
import hashlib
import secrets
import sys
from pathlib import Path

# macOS ships Python 3.9, whose hashlib has no scrypt, and the failure
# without this is an AttributeError three frames deep -- which tells someone
# nothing about what to do next. This script is otherwise pure standard
# library, so a new enough Python is the only requirement it has.
if sys.version_info < (3, 11) or not hasattr(hashlib, "scrypt"):
    found = ".".join(str(n) for n in sys.version_info[:3])
    print(
        f"This needs Python 3.11 or newer, and found {found} at {sys.executable}.\n"
        "\nmacOS ships an old one. Try:\n"
        "\n    python3.12 scripts/set_passphrase.py\n"
        "\nor use the app's own Python:\n"
        "\n    .venv/bin/python scripts/set_passphrase.py\n",
        file=sys.stderr,
    )
    raise SystemExit(1)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from podcut.auth import check_passphrase, hash_passphrase  # noqa: E402

#: Four words from a list this size is about 50 bits -- far past anything
#: guessable through a login that takes 70ms a try and locks out after eight.
WORDS = (
    "anchor amber autumn basket beacon bramble candle cedar cinder clover "
    "copper cobalt coral cotton crimson dapple ember fathom fennel ferry "
    "flint garnet gather ginger granite harbor hazel heather indigo ivory "
    "juniper kettle lantern lattice linen marble meadow mellow mortar nectar "
    "oasis olive orchard paddle parcel pebble pewter pigeon pillar plover "
    "quarry quince ramble rattle ribbon rosemary saffron sandal sepia shale "
    "sorrel spindle sprout squall stencil sumac tamarind teal thicket "
    "thimble timber tinder topaz trellis tulip umber velvet vellum walnut "
    "willow window winter yarrow yonder zephyr"
).split()


# Six words from this list is 38 bits. That number has to carry the whole
# defence, because the sign-in lockout cannot be relied on in a hosted
# deployment: the web container autoscales, and each new one starts with a
# fresh failure count, so an attacker who sends load gets more budget rather
# than less. At the measured ~16 scrypt verifications a second per container,
# 38 bits is centuries; four words was 18 days.
SUGGESTED_WORDS = 6

# A hand-written passphrase gets a floor instead. Not equivalent to the
# suggestion -- 12 characters of someone's own choosing is far less than 38
# bits -- but it rules out the handful that would fall immediately.
MINIMUM_LENGTH = 12


def modal_command() -> str:
    """How to invoke modal *here*, so the printed line can be pasted as-is.

    `pip install modal` into a venv does not put `modal` on the PATH, and
    modal itself warns about this -- so printing a bare `modal` handed
    somebody a command that fails with "command not found" at the one step
    where they are copying a 60-character hash and least able to tell a typo
    from a real error.
    """
    local = Path(__file__).resolve().parent.parent / ".venv" / "bin" / "modal"
    return str(local) if local.exists() else "modal"


def suggest() -> str:
    # Without replacement: a repeated word costs entropy and, on the one line
    # someone is most likely to copy, reads as a bug.
    picked: list[str] = []
    while len(picked) < SUGGESTED_WORDS:
        word = secrets.choice(WORDS)
        if word not in picked:
            picked.append(word)
    return "-".join(picked)


def main() -> int:
    print(__doc__.strip().split("\n\n")[0])
    print()
    print(f"If you want one: {suggest()}")
    print()

    first = getpass.getpass("Passphrase (not shown): ")
    if len(first) < MINIMUM_LENGTH:
        print(
            f"\nToo short -- at least {MINIMUM_LENGTH} characters."
            "\nOr press ctrl-c and use the suggestion above, which is stronger"
            "\nthan anything of that length you would make up.",
            file=sys.stderr,
        )
        return 1
    if first != getpass.getpass("Again: "):
        print("\nThose did not match.", file=sys.stderr)
        return 1

    stored = hash_passphrase(first)
    # Prove the thing being printed actually accepts what was typed, rather
    # than discovering otherwise at the sign-in page of a live deployment.
    if not check_passphrase(first, stored):
        print("\nThe hash did not verify. Do not use it.", file=sys.stderr)
        return 1

    print("\nThe hash (safe to paste into a secret store; not the passphrase):\n")
    print(f"PODCUT_PASSPHRASE_HASH={stored}")
    print()
    # One line, not two joined by a backslash. The wrapped version read
    # better and copied worse: half a command pasted into a shell is a
    # prompt that sits there looking broken, at the step where someone is
    # least sure what they are doing.
    print("Run this next, exactly as it is -- it is one line:\n")
    print(f"  {modal_command()} secret create podcast-editor "
          f"PODCUT_PASSPHRASE_HASH='{stored}'")
    print()
    print("Keep the passphrase itself in a password manager. It is not")
    print("recoverable from the hash, and nothing here has stored it.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
