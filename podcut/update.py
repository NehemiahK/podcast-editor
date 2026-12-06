"""Updating the app in place, from a one-click button in the window.

Why this exists
---------------
He is not going to run an installer again. If a fix means "download this,
double-click that, and do it in the right order", the fix does not reach him
and he keeps the broken version. So the app checks for a new one when it
starts and offers a button.

This is the only code in the project that downloads something and then runs
it, which makes it the only code here that can turn a bad day for the person
publishing into a compromised Mac for the person reading. Four rules follow
from that, and all four are enforced below rather than documented:

1. **Nothing is trusted because it arrived over HTTPS.** Every update is
   signed with an Ed25519 key that lives on the publisher's own machine and
   never goes near the server the update is fetched from. The public half is
   baked into this file. A hijacked URL, a compromised hosting account or a
   man in the middle gets to serve bytes; it does not get to install them.
2. **The signature covers the hash, and the hash covers the code.** The
   manifest names the zip's SHA-256; the signature covers the manifest. So
   the zip can come from anywhere -- a CDN, a redirect, a release asset --
   and still cannot be swapped.
3. **The archive is treated as hostile until it is on disk and checked.**
   Size caps before and after decompression, no absolute paths, no `..`, no
   symlinks, no device files, one known top-level directory, and the version
   inside has to match the version that was signed.
4. **Nothing from the archive is executed to install it.** The update is a
   file replacement, not a setup script. If the dependencies changed, that is
   precisely the case this cannot do safely, so it refuses and says so.

Anything that fails puts the previous version back.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import ssl
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from . import __version__

#: The publisher's Ed25519 public key, hex. The private half is not in this
#: repository and must not be: it belongs on one laptop, backed up offline.
#: scripts/make_signing_key.py makes a pair and prints the line to paste here.
PUBLIC_KEY_HEX = "d49cc85847a0bd074e31b4d93d564f70c3864857697e72d52b2e1f372f09efdd"

#: What an unconfigured build carries. Kept as its own constant so that
#: "has anyone set updating up?" is a question about this value and not about
#: whatever PUBLIC_KEY_HEX happens to be today -- comparing against the live
#: key would make every copy running an overridden key look unconfigured.
PLACEHOLDER_KEY = "0" * 64

#: Where to ask. A static file; no server, no account, nothing running when
#: the app is closed. This is a GitHub release asset: `releases/latest/...`
#: always resolves to the newest published release, so the URL never changes
#: and nothing here needs editing to ship a new version.
DEFAULT_FEED_URL = (
    "https://github.com/NehemiahK/podcast-editor/releases/latest/download/latest.json"
)

#: Caps. The real zip is about 200 KB, so these are three orders of magnitude
#: of headroom and still bound what a hostile response can cost us.
MAX_FEED_BYTES = 64 * 1024
MAX_ZIP_BYTES = 64 * 1024 * 1024
MAX_UNPACKED_BYTES = 256 * 1024 * 1024
MAX_MEMBERS = 2000
FEED_TIMEOUT_S = 6.0
DOWNLOAD_TIMEOUT_S = 120.0

#: The paths an update may replace, which is the same list install.sh copies.
#: Anything outside it -- .venv, the models, episodes, speakers.json, .env --
#: is never touched, so an update cannot cost him his work or his API key.
REPLACEABLE = (
    "podcut",
    "scripts",
    "tests",
    "install.sh",
    "Install Podcast Editor.command",
    "pyproject.toml",
    "requirements.lock",
    "README.md",
    "GUIDE.md",
    ".env.example",
)


class UpdateError(Exception):
    """Something was wrong with an update. The message is shown to the user."""


class Untrusted(UpdateError):
    """The update did not verify. Deliberately a different kind of problem."""


# --------------------------------------------------------------- settings


@dataclass(frozen=True)
class UpdateConfig:
    enabled: bool = True
    feed_url: str = DEFAULT_FEED_URL
    public_key: str = PUBLIC_KEY_HEX
    #: Set by the tests to allow a file:// feed and a checkout as the target.
    allow_insecure: bool = False

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "UpdateConfig":
        e = os.environ if env is None else env
        raw = e.get("PODCUT_UPDATE_ENABLED", "")
        return cls(
            enabled=raw.strip().lower() not in ("0", "false", "no", "off"),
            feed_url=e.get("PODCUT_UPDATE_URL") or DEFAULT_FEED_URL,
            public_key=e.get("PODCUT_UPDATE_KEY") or PUBLIC_KEY_HEX,
            allow_insecure=e.get("PODCUT_UPDATE_ALLOW_INSECURE", "") == "1",
        )

    def configured(self) -> bool:
        """Whether updating can work at all, as opposed to being switched off.

        An unset key or the placeholder feed means nobody has published yet;
        the window says nothing rather than reporting an error at him.
        """
        return (
            self.enabled
            and self.public_key not in ("", PLACEHOLDER_KEY)
            and bool(self.feed_url)
            and not self.feed_url.startswith("https://example.invalid/")
        )


# --------------------------------------------------------------- versions


def parse_version(text: str) -> tuple[int, ...]:
    """"0.2.10" -> (0, 2, 10). Strict: anything else is not a version.

    Being strict here is a safety property, not tidiness. A version that
    parses loosely is a version an attacker can make compare however they
    like, and the only thing standing between a signed 0.1.0 and a replay of
    it is this comparison.
    """
    parts = text.strip().split(".")
    if not 1 <= len(parts) <= 4 or not all(p.isdigit() and len(p) <= 6 for p in parts):
        raise UpdateError(f"{text!r} is not a version number")
    return tuple(int(p) for p in parts)


def current_version() -> str:
    return __version__


# --------------------------------------------------------------- manifest


@dataclass(frozen=True)
class Manifest:
    version: str
    url: str
    sha256: str
    size: int
    notes: str = ""
    #: Set by the publisher when an update needs the installer run again --
    #: a new dependency, a new Python. Those cannot be done by replacing
    #: files, so the app says so instead of half-doing it.
    needs_installer: bool = False
    raw: dict = field(default_factory=dict, repr=False)


def canonical(manifest: dict) -> bytes:
    """The exact bytes that get signed, independent of how the JSON was laid out."""
    return json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")


def verify_feed(document: bytes, public_key_hex: str) -> Manifest:
    """Parse `{"signature": hex, "manifest": {...}}` and check the signature.

    Raises `Untrusted` for anything that does not verify, and plain
    `UpdateError` for a document that is merely malformed. The caller treats
    them differently: malformed is a bad publish, untrusted is an attack.
    """
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        doc = json.loads(document.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdateError(f"the update feed is not readable JSON ({exc})") from exc
    if not isinstance(doc, dict):
        raise UpdateError("the update feed is not an object")

    signature, manifest = doc.get("signature"), doc.get("manifest")
    if not isinstance(signature, str) or not isinstance(manifest, dict):
        raise UpdateError("the update feed is missing its signature or manifest")

    try:
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex))
        raw_signature = bytes.fromhex(signature)
    except ValueError as exc:
        raise UpdateError(f"the signing key or signature is not hex ({exc})") from exc

    try:
        key.verify(raw_signature, canonical(manifest))
    except InvalidSignature as exc:
        raise Untrusted(
            "This update was not published by whoever set up this app, so "
            "nothing was installed."
        ) from exc

    # Only now is the content worth reading at all.
    try:
        version = str(manifest["version"])
        url = str(manifest["url"])
        sha256 = str(manifest["sha256"]).lower()
        size = int(manifest["size"])
    except (KeyError, TypeError, ValueError) as exc:
        raise UpdateError(f"the signed manifest is incomplete ({exc})") from exc

    parse_version(version)
    if len(sha256) != 64 or any(c not in "0123456789abcdef" for c in sha256):
        raise UpdateError("the signed manifest's sha256 is not a sha256")
    if not 0 < size <= MAX_ZIP_BYTES:
        raise UpdateError(f"the signed manifest's size is implausible ({size})")

    return Manifest(
        version=version, url=url, sha256=sha256, size=size,
        notes=str(manifest.get("notes", ""))[:2000],
        needs_installer=bool(manifest.get("needs_installer", False)),
        raw=manifest,
    )


# --------------------------------------------------------------- the check


@dataclass(frozen=True)
class Status:
    """What the window shows. Every field is safe to put on screen."""

    current: str
    enabled: bool
    available: bool = False
    version: str = ""
    notes: str = ""
    needs_installer: bool = False
    #: Why there is nothing to offer, when that is worth saying. Empty when
    #: the answer is simply "you are up to date".
    problem: str = ""
    can_apply: bool = False


def trust() -> ssl.SSLContext:
    """The root certificates to verify the update server against.

    A Python installed from python.org -- which is what install.sh fetches
    when the Mac has none new enough -- ships no root certificates of its
    own, so `ssl.create_default_context()` alone verifies nothing and every
    https fetch fails with CERTIFICATE_VERIFY_FAILED. certifi comes in with
    the app's own dependencies and carries the bundle pip itself uses.

    This is worth a named function and a test because of how it fails: the
    update check is deliberately silent about network trouble, so a missing
    certificate store does not look like a bug. It looks like an app that
    never has an update available, for as long as it is installed.
    """
    try:
        import certifi
    except ImportError:                 # fall back to a system store if any
        return ssl.create_default_context()
    return ssl.create_default_context(cafile=certifi.where())


def _open(url: str, *, cfg: UpdateConfig, timeout: float, cap: int) -> bytes:
    """Fetch a bounded number of bytes over verified HTTPS, and no further.

    `urlopen` follows redirects, so the scheme is re-checked on the response:
    an https feed that redirects to http would otherwise downgrade silently.
    """
    scheme = urlparse(url).scheme
    allowed = ("https", "file") if cfg.allow_insecure else ("https",)
    if scheme not in allowed:
        raise Untrusted(f"updates must come over https, not {scheme or 'nothing'}")

    context = trust() if scheme == "https" else None
    request = Request(url, headers={"User-Agent": "podcast-editor-updater"})
    with urlopen(request, timeout=timeout, context=context) as response:
        final = urlparse(response.geturl()).scheme
        if final not in allowed:
            raise Untrusted(f"the update server redirected to {final}, which is not https")
        declared = response.headers.get("Content-Length")
        if declared is not None and declared.isdigit() and int(declared) > cap:
            raise UpdateError(f"the update server offered {declared} bytes; the cap is {cap}")
        # One byte past the cap, so a response that lies about its length is
        # caught by what it actually sends rather than what it claimed.
        body = response.read(cap + 1)
    if len(body) > cap:
        raise UpdateError(f"the update was larger than the {cap}-byte cap")
    return body


def check(cfg: UpdateConfig | None = None) -> Status:
    """Ask whether there is a newer version. Never raises: this runs on launch.

    A failed check is not something to interrupt him with -- the wifi is
    down, the host is having a day -- so the problem is recorded and the
    window stays quiet about it unless something asks.
    """
    cfg = cfg or UpdateConfig.from_env()
    now = current_version()
    if not cfg.enabled:
        return Status(current=now, enabled=False, problem="updates are switched off")
    if not cfg.configured():
        return Status(current=now, enabled=True,
                      problem="no update source has been set up for this copy")
    try:
        manifest = verify_feed(
            _open(cfg.feed_url, cfg=cfg, timeout=FEED_TIMEOUT_S, cap=MAX_FEED_BYTES),
            cfg.public_key,
        )
    except UpdateError as exc:
        return Status(current=now, enabled=True, problem=str(exc))
    except Exception as exc:  # network, DNS, TLS, a host that is simply down
        return Status(current=now, enabled=True,
                      problem=f"could not reach the update server ({exc.__class__.__name__})")

    if parse_version(manifest.version) <= parse_version(now):
        return Status(current=now, enabled=True)

    where = home_dir()
    writable = where is not None and os.access(where, os.W_OK)
    return Status(
        current=now, enabled=True, available=True, version=manifest.version,
        notes=manifest.notes, needs_installer=manifest.needs_installer,
        can_apply=writable and not manifest.needs_installer,
        problem="" if writable else "this copy of the app cannot update itself in place",
    )


# --------------------------------------------------------------- the files


def home_dir() -> Path | None:
    """The folder holding the code the app is running, if it may be replaced.

    Returns None for a development checkout. Self-updating a checkout would
    throw away uncommitted work and replace a git tree with a release zip,
    which is never what anyone wanted.
    """
    root = Path(__file__).resolve().parent.parent
    if (root / ".git").exists() and os.environ.get("PODCUT_UPDATE_ALLOW_INSECURE") != "1":
        return None
    return root


def _safe_extract(archive: Path, into: Path, version: str) -> Path:
    """Unpack a zip we do not trust, and return its single top-level folder.

    Everything here is a rejection rather than a repair. A zip that wants to
    write outside its folder, or is a symlink farm, or decompresses to a
    hundred times its size, is not a damaged update to be salvaged; it is not
    an update.
    """
    into.mkdir(parents=True, exist_ok=True)
    top = f"PodcastEditor-{version}"
    total = 0
    with zipfile.ZipFile(archive) as zf:
        members = zf.infolist()
        if len(members) > MAX_MEMBERS:
            raise Untrusted(f"the update holds {len(members)} files; the cap is {MAX_MEMBERS}")
        for info in members:
            name = info.filename
            if info.create_system == 3 and (info.external_attr >> 16) & 0o170000 not in (
                0o100000, 0o040000, 0
            ):
                raise Untrusted(f"the update contains a link or a device file ({name})")
            path = Path(name)
            if path.is_absolute() or ".." in path.parts or name.startswith("/"):
                raise Untrusted(f"the update tries to write outside its folder ({name})")
            if not path.parts or path.parts[0] != top:
                raise Untrusted(
                    f"the update's contents are not where the signed version says "
                    f"they are ({name!r} is not under {top}/)"
                )
            total += info.file_size
            if total > MAX_UNPACKED_BYTES:
                raise Untrusted("the update decompresses to more than the cap allows")
        zf.extractall(into)

    root = into / top
    if not (root / "podcut" / "__init__.py").is_file():
        raise UpdateError("the update does not look like this app")
    # The version in the code has to be the version that was signed, or a
    # signed manifest for 0.3.0 could ship the contents of 0.1.0.
    text = (root / "podcut" / "__init__.py").read_text(encoding="utf-8", errors="replace")
    if f'__version__ = "{version}"' not in text:
        raise Untrusted(
            f"The update says it is version {version}, but the code inside it "
            "says something else, so nothing was installed."
        )
    return root


def _same_requirements(staged: Path, live: Path) -> bool:
    """Whether the dependencies are unchanged, so file replacement is enough."""
    name = "requirements.lock"
    new, old = staged / name, live / name
    if not new.is_file() or not old.is_file():
        return False
    return new.read_bytes() == old.read_bytes()


def apply(cfg: UpdateConfig | None = None, *, status: Status | None = None) -> str:
    """Download, verify, install, and return the version now on disk.

    The swap is per-path renames into a holding folder, so a failure halfway
    through is recoverable: everything already moved goes back before this
    raises. The last thing it writes is the marker the window reads after the
    restart, so a half-applied update cannot look like a finished one.
    """
    cfg = cfg or UpdateConfig.from_env()
    live = home_dir()
    if live is None:
        raise UpdateError(
            "this copy runs from a source checkout, so it does not update itself."
        )

    manifest = verify_feed(
        _open(cfg.feed_url, cfg=cfg, timeout=FEED_TIMEOUT_S, cap=MAX_FEED_BYTES),
        cfg.public_key,
    )
    if parse_version(manifest.version) <= parse_version(current_version()):
        raise UpdateError(f"already running {current_version()}")
    if manifest.needs_installer:
        raise UpdateError(
            f"version {manifest.version} needs the installer run again; "
            "it cannot be applied from inside the app."
        )

    work = Path(tempfile.mkdtemp(prefix="podcut-update-", dir=live.parent))
    try:
        body = _open(manifest.url, cfg=cfg, timeout=DOWNLOAD_TIMEOUT_S, cap=MAX_ZIP_BYTES)
        if len(body) != manifest.size:
            raise Untrusted(
                "The file that arrived is the wrong size, so nothing was "
                f"installed. (got {len(body)} bytes, expected {manifest.size})"
            )
        digest = hashlib.sha256(body).hexdigest()
        if digest != manifest.sha256:
            raise Untrusted(
                "The file that arrived is not the one that was published, so "
                "nothing was installed."
            )

        archive = work / "update.zip"
        archive.write_bytes(body)
        staged = _safe_extract(archive, work / "unpacked", manifest.version)

        if not _same_requirements(staged, live):
            raise UpdateError(
                f"version {manifest.version} changes the packages the app needs, "
                "which the app cannot install while running on them. Ask for the "
                "installer instead."
            )

        previous = work / "previous"
        previous.mkdir()
        moved: list[tuple[Path, Path]] = []
        try:
            for name in REPLACEABLE:
                incoming = staged / name
                if not incoming.exists():
                    continue
                current = live / name
                if current.exists():
                    shutil.move(str(current), str(previous / name))
                    moved.append((previous / name, current))
                shutil.move(str(incoming), str(current))
        except Exception:
            for backup, destination in reversed(moved):
                if destination.exists():
                    shutil.rmtree(destination, ignore_errors=True) if destination.is_dir() \
                        else destination.unlink(missing_ok=True)
                shutil.move(str(backup), str(destination))
            raise

        # Written last, and only on success: the window reads this after the
        # restart to tell him the update is the reason it reopened.
        mark_applied(live, manifest.version)
        return manifest.version
    finally:
        shutil.rmtree(work, ignore_errors=True)


# --------------------------------------------------------------- restarting


def marker_path(live: Path | None = None) -> Path | None:
    where = live or home_dir()
    return None if where is None else where / ".update-applied"


def mark_applied(live: Path, version: str) -> None:
    path = marker_path(live)
    if path is not None:
        path.write_text(version, encoding="utf-8")


def take_applied() -> str:
    """The version an update just installed, once. Empty if this is a normal start."""
    path = marker_path()
    if path is None or not path.is_file():
        return ""
    try:
        version = path.read_text(encoding="utf-8").strip()[:32]
        path.unlink()
    except OSError:
        return ""
    return version


def bundle_path() -> Path | None:
    """The .app this process is running inside, if it is running inside one.

    The bundle's launcher execs its own copy of the Python binary from
    Contents/MacOS, which is what makes this derivable at all.
    """
    executable = Path(sys.executable).resolve()
    for parent in executable.parents:
        if parent.suffix == ".app":
            return parent
    return None


def restart_command() -> list[str] | None:
    """How to start a fresh copy of the app, or None if that is not knowable."""
    bundle = bundle_path()
    if bundle is not None and sys.platform == "darwin":
        return ["open", "-n", "-a", str(bundle)]
    return None
