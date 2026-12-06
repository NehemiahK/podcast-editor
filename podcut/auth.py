"""Sign-in, for when this runs somewhere other than his own Mac.

On his Mac there is nothing to protect: the server binds to 127.0.0.1 and
the only client is the window in front of him. Hosted, the same server is
reachable by anyone who finds the URL, and behind it sit his recordings, his
transcripts and an Anthropic key that bills him. So hosted mode will not
start without a passphrase, and every route refuses without a session.

Three decisions worth stating, because each is the sort of thing that is
quietly wrong in a lot of one-user apps:

1. **The passphrase is never stored, only its scrypt hash.** Reading the
   deployment's secrets does not hand anyone the passphrase itself, which
   matters because people reuse them.
2. **The cookie is signed, not a database row.** There is no session table to
   lose when the container is recycled -- and on serverless that happens all
   the time, so a server-side session store would log him out at random.
3. **The signing key is derived from the stored hash.** Changing the
   passphrase therefore invalidates every existing session for free, which is
   the behaviour you want the day you think someone has it.

No new dependencies: scrypt and hmac are both in the standard library.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import time
from dataclasses import dataclass

#: scrypt parameters. n=2**15 costs about 100ms per attempt here, which is
#: irrelevant once a day for him and ruinous for anyone guessing.
_SCRYPT_N = 1 << 15
_SCRYPT_R = 8
_SCRYPT_P = 1
#: OpenSSL defaults to a 32 MiB ceiling and these parameters need exactly
#: 128*N*r = 32 MiB, so it refuses by a hair unless the limit is raised.
#: Stated rather than tuned down: lowering N to fit would weaken the hash.
_SCRYPT_MAXMEM = 128 * _SCRYPT_N * _SCRYPT_R * 2

SESSION_COOKIE = "podcut_session"
#: Long enough that he is not signing in mid-episode, short enough that a
#: cookie copied off a borrowed laptop stops working within the month.
SESSION_SECONDS = 30 * 24 * 3600

#: Brute-force slowing. Not a real rate limiter -- this is one process with
#: one user -- but enough that an online guessing attack is hopeless against
#: a passphrase worth the name, especially with scrypt underneath it.
MAX_ATTEMPTS = 8
LOCKOUT_SECONDS = 300


def hash_passphrase(passphrase: str, salt: bytes | None = None) -> str:
    """`scrypt$<salt>$<hash>`, both halves base64. Safe to put in a secret store."""
    if not passphrase or len(passphrase) < 8:
        raise ValueError("a passphrase needs to be at least 8 characters")
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(
        passphrase.encode("utf-8"), salt=salt,
        n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32, maxmem=_SCRYPT_MAXMEM,
    )
    return f"scrypt${_b64(salt)}${_b64(digest)}"


def check_passphrase(passphrase: str, stored: str) -> bool:
    try:
        scheme, salt_b64, digest_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        salt, expected = _unb64(salt_b64), _unb64(digest_b64)
    except (ValueError, TypeError):
        return False
    actual = hashlib.scrypt(
        passphrase.encode("utf-8"), salt=salt,
        n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=len(expected),
        maxmem=_SCRYPT_MAXMEM,
    )
    return hmac.compare_digest(actual, expected)


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@dataclass(frozen=True)
class Auth:
    """Whether sign-in is required here, and the secret it is checked against."""

    required: bool = False
    stored_hash: str = ""
    #: Set for a real deployment: tells the browser to send the cookie only
    #: over HTTPS. Off on 127.0.0.1, where there is no HTTPS to send it over
    #: and the cookie would simply never arrive.
    secure_cookies: bool = True

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "Auth":
        e = os.environ if env is None else env
        stored = (e.get("PODCUT_PASSPHRASE_HASH") or "").strip()
        hosted = (e.get("PODCUT_HOSTED", "").strip().lower() in ("1", "true", "yes", "on"))
        return cls(
            required=bool(stored) or hosted,
            stored_hash=stored,
            secure_cookies=e.get("PODCUT_INSECURE_COOKIES", "") != "1",
        )

    def usable(self) -> bool:
        """Whether a sign-in could actually succeed.

        `required` without a hash is the dangerous combination -- a deployment
        that demands sign-in and cannot grant it. The server refuses to start
        in that state rather than serving a door nobody can open.
        """
        return bool(self.stored_hash)

    def signing_key(self) -> bytes:
        return hashlib.sha256(b"podcut-session\x00" + self.stored_hash.encode()).digest()

    # ------------------------------------------------------------ sessions

    def issue(self, now: float | None = None) -> str:
        """A signed `<expiry>.<signature>`. No server-side state at all."""
        expires = int((now or time.time()) + SESSION_SECONDS)
        payload = str(expires).encode("ascii")
        signature = hmac.new(self.signing_key(), payload, hashlib.sha256).digest()
        return f"{expires}.{_b64(signature)}"

    def valid(self, token: str | None, now: float | None = None) -> bool:
        if not token or not self.stored_hash:
            return False
        try:
            expires_text, signature_b64 = token.split(".", 1)
            expires = int(expires_text)
            signature = _unb64(signature_b64)
        except (ValueError, TypeError):
            return False
        expected = hmac.new(
            self.signing_key(), expires_text.encode("ascii"), hashlib.sha256
        ).digest()
        # Signature first, then expiry: never branch on an unverified value.
        if not hmac.compare_digest(signature, expected):
            return False
        return (now or time.time()) < expires


class Attempts:
    """Counts failed sign-ins and locks out for a while. One process, one user."""

    def __init__(self, maximum: int = MAX_ATTEMPTS, lockout: float = LOCKOUT_SECONDS):
        self.maximum = maximum
        self.lockout = lockout
        self.failures = 0
        self.locked_until = 0.0

    def locked_for(self, now: float | None = None) -> float:
        remaining = self.locked_until - (now or time.time())
        return remaining if remaining > 0 else 0.0

    def record_failure(self, now: float | None = None) -> None:
        self.failures += 1
        if self.failures >= self.maximum:
            self.locked_until = (now or time.time()) + self.lockout
            self.failures = 0

    def record_success(self) -> None:
        self.failures = 0
        self.locked_until = 0.0
