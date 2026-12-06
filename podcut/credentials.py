"""Where the Anthropic API key lives.

The point of this module is that nobody has to edit a file or export a shell
variable to use the AI pass. The key is typed once into the window and stored
in the macOS Keychain, encrypted at rest alongside every other password on the
machine.

Two rules it keeps:

* The key is never passed as a command-line argument, so it never appears in
  the process list. The Keychain is reached through the Security framework
  directly, not the `security` CLI.
* The key is never returned to the page, logged, or put in an error message.
  The page only ever learns whether one is set, and the last four characters,
  which is enough to tell two keys apart.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

SERVICE = "Podcast Editor"
ACCOUNT = "anthropic-api-key"
ENV_VAR = "ANTHROPIC_API_KEY"


class KeyStore:
    """A place to keep one secret."""

    name = "none"

    def read(self) -> str | None:
        raise NotImplementedError

    def write(self, secret: str) -> None:
        raise NotImplementedError

    def clear(self) -> None:
        raise NotImplementedError


class KeychainStore(KeyStore):
    """The macOS Keychain, via the Security framework."""

    name = "keychain"

    def __init__(self):
        from Security import (  # noqa: F401  (import proves it is usable)
            SecItemAdd,
            SecItemCopyMatching,
            SecItemDelete,
            kSecAttrAccount,
            kSecAttrService,
            kSecClass,
            kSecClassGenericPassword,
            kSecMatchLimit,
            kSecMatchLimitOne,
            kSecReturnData,
            kSecValueData,
        )

        self._sec = {
            "add": SecItemAdd, "find": SecItemCopyMatching, "delete": SecItemDelete,
            "cls": kSecClass, "generic": kSecClassGenericPassword,
            "service": kSecAttrService, "account": kSecAttrAccount,
            "value": kSecValueData, "returns": kSecReturnData,
            "limit": kSecMatchLimit, "one": kSecMatchLimitOne,
        }

    def _query(self) -> dict:
        s = self._sec
        return {s["cls"]: s["generic"], s["service"]: SERVICE, s["account"]: ACCOUNT}

    def read(self) -> str | None:
        s = self._sec
        query = {**self._query(), s["returns"]: True, s["limit"]: s["one"]}
        status, data = s["find"](query, None)
        if status != 0 or data is None:
            return None
        try:
            return bytes(data).decode("utf-8").strip() or None
        except UnicodeDecodeError:
            return None

    def write(self, secret: str) -> None:
        s = self._sec
        self.clear()
        status, _ = s["add"]({**self._query(), s["value"]: secret.encode("utf-8")}, None)
        if status != 0:
            raise RuntimeError(f"the Keychain refused to store the key (status {status})")

    def clear(self) -> None:
        self._sec["delete"](self._query())


class FileStore(KeyStore):
    """Fallback for machines without the Keychain: one file, owner-readable."""

    name = "file"

    def __init__(self, path: Path):
        self.path = Path(path)

    def read(self) -> str | None:
        try:
            return self.path.read_text(encoding="utf-8").strip() or None
        except (FileNotFoundError, OSError):
            return None

    def write(self, secret: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Create it empty with the right mode first, so the secret is never
        # briefly world-readable between the write and the chmod.
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                     stat.S_IRUSR | stat.S_IWUSR)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(secret)

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)


def default_store(fallback_dir: Path | None = None) -> KeyStore:
    try:
        return KeychainStore()
    except Exception:
        base = Path(fallback_dir or Path.home() / ".podcut")
        return FileStore(base / "api-key")


class Credentials:
    """Read and write the key, wherever it happens to live.

    An `ANTHROPIC_API_KEY` in the environment wins over the stored one, so a
    developer running from a terminal is not surprised by a key they forgot
    they saved.
    """

    def __init__(self, store: KeyStore | None = None, env: dict | None = None):
        self.store = store or default_store()
        self.env = os.environ if env is None else env

    def read(self) -> str | None:
        from_env = (self.env.get(ENV_VAR) or "").strip()
        return from_env or self.store.read()

    def source(self) -> str | None:
        if (self.env.get(ENV_VAR) or "").strip():
            return "environment"
        return self.store.name if self.store.read() else None

    def save(self, key: str) -> None:
        key = (key or "").strip()
        if not key:
            raise ValueError("no key given")
        if len(key) < 20 or " " in key or "\n" in key:
            raise ValueError(
                "that does not look like an API key. It is one long line "
                "beginning with sk-ant-"
            )
        self.store.write(key)

    def forget(self) -> None:
        self.store.clear()

    def hint(self) -> str | None:
        """The last four characters, to tell two keys apart. Never the key."""
        key = self.read()
        return key[-4:] if key and len(key) >= 4 else None


def check(key: str | None, model: str, client=None) -> tuple[bool, str]:
    """Ask the API whether this key works, as cheaply as a request can be.

    Returns (ok, message). The message is written for someone who has never
    seen an HTTP status code.
    """
    if not key and client is None:
        return False, "No key is saved yet."
    try:
        if client is None:
            import anthropic

            client = anthropic.Anthropic(api_key=key)
        client.messages.create(
            model=model,
            max_tokens=1,
            messages=[{"role": "user", "content": "hi"}],
        )
    except Exception as exc:
        text = str(exc).lower()
        if "authentication" in text or "x-api-key" in text or "401" in text:
            return False, "That key was not accepted. Check it was copied in full."
        if "credit balance" in text or "billing" in text:
            return False, "The key works, but the account has no credit left."
        if "not_found" in text or "404" in text:
            return False, f"The key works, but it cannot use {model}."
        if "connection" in text or "timeout" in text:
            return False, "Could not reach the internet to check the key."
        return False, f"The key could not be checked: {exc.__class__.__name__}"
    return True, "The key works."
