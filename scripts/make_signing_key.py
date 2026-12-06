#!/usr/bin/env python3
"""Make the Ed25519 key pair that updates are signed with. Run this once.

    scripts/make_signing_key.py

The private half is what lets you push code to his Mac. Nothing else does --
not your GitHub account, not the host the zip sits on -- so it is worth
treating like the key to the house:

  * it is written to ~/.podcast-editor-signing-key, mode 0600
  * it is not in this repository, and must never be committed
  * back it up somewhere offline. Losing it means no more updates can be
    published for the copies already installed; they keep working, but the
    only way to move them forward is a fresh install with a new key.

The public half goes into podcut/update.py, printed at the end ready to paste.
Anyone may have it.
"""

from __future__ import annotations

import argparse
import os
import stat
import sys
from pathlib import Path

DEFAULT_PATH = Path.home() / ".podcast-editor-signing-key"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--out", type=Path, default=DEFAULT_PATH,
                    help=f"where to write the private key (default: {DEFAULT_PATH})")
    ap.add_argument("--force", action="store_true",
                    help="overwrite an existing key (this invalidates published updates)")
    args = ap.parse_args(argv)

    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    except ImportError:
        print("This needs the app's own Python: .venv/bin/python scripts/make_signing_key.py",
              file=sys.stderr)
        return 1

    out = args.out.expanduser()
    if out.exists() and not args.force:
        print(f"There is already a key at {out}.\n"
              "Keep it -- replacing it stops every copy already installed from\n"
              "accepting updates. Use --force only if you mean exactly that.",
              file=sys.stderr)
        return 1

    key = Ed25519PrivateKey.generate()
    private = key.private_bytes_raw().hex()
    public = key.public_key().public_bytes_raw().hex()

    # Created empty and locked down *before* the secret goes into it, so there
    # is no instant where it sits on disk world-readable.
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, (private + "\n").encode("ascii"))
    finally:
        os.close(fd)
    os.chmod(out, stat.S_IRUSR | stat.S_IWUSR)

    print(f"Private key written to {out} (mode 0600). Back it up offline.\n")
    print("Now paste this line into podcut/update.py, replacing the zeros:\n")
    print(f'PUBLIC_KEY_HEX = "{public}"\n')
    print("Then set DEFAULT_FEED_URL in the same file to wherever you will put")
    print("latest.json, rebuild the release, and install that build on his Mac.")
    print("Updates can only be accepted by a copy that already has the key.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
