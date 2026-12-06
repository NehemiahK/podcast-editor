#!/usr/bin/env python3
"""Sign a release so the installed app will accept it.

    scripts/make_release.py                       # build the zip
    scripts/publish_update.py --url https://…/PodcastEditor-0.2.0.zip

That writes dist/latest.json. Publishing is then two uploads to any static
host -- a GitHub release works, and costs nothing:

    1. the zip, at exactly the --url you passed
    2. latest.json, at the URL in podcut/update.py's DEFAULT_FEED_URL

Order matters. Upload the zip first: the moment latest.json is readable,
every installed copy will offer the update and try to fetch that URL.

The app checks the signature against the key baked into it, so an update
cannot be installed by anyone who does not hold the private half -- including
whoever happens to control the host. If the host serves something else, the
app says so and installs nothing.

Use --needs-installer for a version that changes requirements.lock or the
Python it needs. The app will tell him a new version exists and that it needs
a hand, rather than trying to swap dependencies out from under itself.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from podcut import __version__  # noqa: E402
from podcut.update import PUBLIC_KEY_HEX, canonical, parse_version, verify_feed  # noqa: E402

DEFAULT_KEY = Path.home() / ".podcast-editor-signing-key"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--url", required=True,
                    help="the public https URL the zip will be reachable at")
    ap.add_argument("--zip", type=Path,
                    default=ROOT / "dist" / f"PodcastEditor-{__version__}.zip")
    ap.add_argument("--key", type=Path, default=DEFAULT_KEY)
    ap.add_argument("--notes", default="",
                    help="one or two plain sentences, shown to him in the window")
    ap.add_argument("--needs-installer", action="store_true",
                    help="this version cannot be applied in place")
    ap.add_argument("--out", type=Path, default=ROOT / "dist" / "latest.json")
    args = ap.parse_args(argv)

    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    except ImportError:
        print("Run this with the app's Python: .venv/bin/python scripts/publish_update.py …",
              file=sys.stderr)
        return 1

    if not args.url.startswith("https://"):
        print("The zip has to be served over https; the app refuses anything else.",
              file=sys.stderr)
        return 1
    if not args.zip.is_file():
        print(f"No zip at {args.zip}. Run scripts/make_release.py first.", file=sys.stderr)
        return 1
    if not args.key.expanduser().is_file():
        print(f"No signing key at {args.key}. Run scripts/make_signing_key.py once.",
              file=sys.stderr)
        return 1

    body = args.zip.read_bytes()
    parse_version(__version__)          # refuse to publish an unparseable version
    manifest = {
        "version": __version__,
        "url": args.url,
        "sha256": hashlib.sha256(body).hexdigest(),
        "size": len(body),
        "notes": args.notes.strip(),
        "needs_installer": bool(args.needs_installer),
    }

    secret = bytes.fromhex(args.key.expanduser().read_text(encoding="ascii").strip())
    key = Ed25519PrivateKey.from_private_bytes(secret)
    document = {
        "signature": key.sign(canonical(manifest)).hex(),
        "manifest": manifest,
    }
    text = json.dumps(document, indent=2, sort_keys=True) + "\n"

    # Verify what we are about to publish with the same code the app uses, so
    # a mismatch between this key and the one baked in is caught here and not
    # on his Mac.
    public = key.public_key().public_bytes_raw().hex()
    verify_feed(text.encode("utf-8"), public)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8")

    print(f"Signed {args.zip.name} as version {__version__}")
    print(f"  sha256  {manifest['sha256']}")
    print(f"  size    {manifest['size']} bytes")
    print(f"  written {args.out}")
    if public != PUBLIC_KEY_HEX:
        print("\nWARNING: this key is not the one in podcut/update.py.")
        print(f"  signed with  {public}")
        print(f"  app trusts   {PUBLIC_KEY_HEX}")
        print("Installed copies will refuse this update. Fix the key before uploading.")
        return 1
    print("\nUpload the zip to the --url first, then latest.json.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
