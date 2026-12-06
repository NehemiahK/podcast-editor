"""The self-updater, which is the one place here that installs code.

Most of this file is about refusal. The happy path is three assertions; the
rest is every way a hostile or broken update has to fail, because the cost of
getting this wrong is not a bad edit, it is someone else's code running on his
Mac. The real signing key is never involved -- each test makes its own pair,
which also means a test can only pass by verifying for the right reason.
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from podcut import update as U

ed25519 = pytest.importorskip(
    "cryptography.hazmat.primitives.asymmetric.ed25519",
    reason="the updater needs cryptography",
)


# ------------------------------------------------------------- the fixtures


@pytest.fixture
def keys():
    """A fresh key pair per test, so nothing passes by reusing a signature."""
    private = ed25519.Ed25519PrivateKey.generate()
    return private, private.public_key().public_bytes_raw().hex()


def release_zip(path: Path, version: str, *, top: str | None = None,
                extra: dict[str, str] | None = None,
                requirements: str = "numpy==2.0.0\n") -> bytes:
    """A zip shaped like scripts/make_release.py's, at `version`."""
    root = top if top is not None else f"PodcastEditor-{version}"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{root}/podcut/__init__.py", f'__version__ = "{version}"\n')
        zf.writestr(f"{root}/podcut/server.py", "# new server\n")
        zf.writestr(f"{root}/requirements.lock", requirements)
        zf.writestr(f"{root}/GUIDE.md", "# the guide\n")
        for name, body in (extra or {}).items():
            zf.writestr(f"{root}/{name}", body)
    return path.read_bytes()


def feed(private, manifest: dict) -> bytes:
    return json.dumps({
        "signature": private.sign(U.canonical(manifest)).hex(),
        "manifest": manifest,
    }).encode()


def manifest_for(zip_path: Path, version: str, **over) -> dict:
    body = zip_path.read_bytes()
    return {
        "version": version,
        "url": zip_path.resolve().as_uri(),
        "sha256": hashlib.sha256(body).hexdigest(),
        "size": len(body),
        "notes": "Faster import.",
        "needs_installer": False,
        **over,
    }


@pytest.fixture
def live(tmp_path, monkeypatch):
    """A pretend installed app: the code paths, a .venv, and his episodes.

    The last two are the point of several tests below -- an update must not be
    able to reach them.
    """
    home = tmp_path / "Podcast Editor"
    (home / "podcut").mkdir(parents=True)
    (home / "podcut" / "__init__.py").write_text('__version__ = "0.1.0"\n')
    (home / "podcut" / "server.py").write_text("# old server\n")
    (home / "requirements.lock").write_text("numpy==2.0.0\n")
    (home / "GUIDE.md").write_text("# old guide\n")
    (home / ".venv" / "bin").mkdir(parents=True)
    (home / ".venv" / "bin" / "python").write_text("#!/bin/sh\n")
    (home / ".env").write_text("ANTHROPIC_API_KEY=sk-ant-secret\n")
    (home / "Episodes").mkdir()
    (home / "Episodes" / "show.podcut").write_text("his work\n")

    monkeypatch.setattr(U, "home_dir", lambda: home)
    monkeypatch.setattr(U, "current_version", lambda: "0.1.0")
    return home


def config(public_key: str, feed_path: Path) -> U.UpdateConfig:
    return U.UpdateConfig(
        enabled=True, feed_url=feed_path.resolve().as_uri(),
        public_key=public_key, allow_insecure=True,
    )


def publish(tmp_path, keys, version="0.2.0", *, zip_kwargs=None, **over) -> Path:
    """Write a signed feed plus its zip, and return the feed's path."""
    private, _ = keys
    archive = tmp_path / f"PodcastEditor-{version}.zip"
    release_zip(archive, version, **(zip_kwargs or {}))
    path = tmp_path / "latest.json"
    path.write_bytes(feed(private, manifest_for(archive, version, **over)))
    return path


# ------------------------------------------------------------- versions


@pytest.mark.parametrize("text,expected", [
    ("0.1.0", (0, 1, 0)), ("1.2.3.4", (1, 2, 3, 4)), ("10", (10,)),
    ("0.2.10", (0, 2, 10)),
])
def test_versions_that_parse(text, expected):
    assert U.parse_version(text) == expected


@pytest.mark.parametrize("text", [
    "", "0.1.0a", "1.0.0-rc1", "v1.0.0", "0.1.0.0.0", "1..0", "0.1.-1",
    "99999999", " ",
])
def test_versions_that_do_not(text):
    """Strictness here is a safety property, not tidiness.

    A version that parses loosely is one an attacker can make compare however
    they like, and this comparison is the only thing standing between a signed
    0.1.0 and a replay of it.
    """
    with pytest.raises(U.UpdateError):
        U.parse_version(text)


def test_a_newer_version_is_offered_and_an_older_one_is_not(tmp_path, keys, live):
    _, public = keys
    assert U.check(config(public, publish(tmp_path, keys, "0.2.0"))).available
    assert not U.check(config(public, publish(tmp_path, keys, "0.1.0"))).available
    assert not U.check(config(public, publish(tmp_path, keys, "0.0.9"))).available


# ------------------------------------------------------------- signatures


def test_the_happy_path_installs_the_new_code(tmp_path, keys, live):
    _, public = keys
    version = U.apply(config(public, publish(tmp_path, keys, "0.2.0")))

    assert version == "0.2.0"
    assert (live / "podcut" / "server.py").read_text() == "# new server\n"
    assert (live / "podcut" / "__init__.py").read_text() == '__version__ = "0.2.0"\n'
    assert (live / "GUIDE.md").read_text() == "# the guide\n"


def test_an_update_signed_by_the_wrong_key_is_refused(tmp_path, keys, live):
    """The one that matters. Whoever controls the host does not control this."""
    attacker = ed25519.Ed25519PrivateKey.generate()
    archive = tmp_path / "evil.zip"
    release_zip(archive, "9.0.0")
    path = tmp_path / "latest.json"
    path.write_bytes(feed(attacker, manifest_for(archive, "9.0.0")))

    _, public = keys
    with pytest.raises(U.Untrusted):
        U.apply(config(public, path))
    assert (live / "podcut" / "server.py").read_text() == "# old server\n"


def test_editing_the_manifest_after_signing_is_refused(tmp_path, keys, live):
    """A signature over the hash is what stops the URL being swapped."""
    private, public = keys
    archive = tmp_path / "PodcastEditor-0.2.0.zip"
    release_zip(archive, "0.2.0")
    manifest = manifest_for(archive, "0.2.0")
    document = json.loads(feed(private, manifest).decode())
    document["manifest"]["url"] = "https://somewhere.else.invalid/evil.zip"
    path = tmp_path / "latest.json"
    path.write_text(json.dumps(document))

    with pytest.raises(U.Untrusted):
        U.apply(config(public, path))


def test_a_feed_with_no_signature_is_refused(tmp_path, keys, live):
    _, public = keys
    path = tmp_path / "latest.json"
    path.write_text(json.dumps({"manifest": {"version": "9.0.0"}}))
    with pytest.raises(U.UpdateError):
        U.apply(config(public, path))


def test_a_zip_that_does_not_match_its_hash_is_refused(tmp_path, keys, live):
    """The signature covers the hash; this is the hash doing its job.

    The tampering is a single bit-flip that leaves the length alone, so this
    can only pass by checking the digest. Adding a file would be caught by the
    size check instead, and would leave the hash untested.
    """
    private, public = keys
    archive = tmp_path / "PodcastEditor-0.2.0.zip"
    release_zip(archive, "0.2.0", extra={"podcut/evil.py": "import os\n"})
    manifest = manifest_for(archive, "0.2.0")        # signed over the real bytes

    body = bytearray(archive.read_bytes())
    body[len(body) // 2] ^= 0xFF
    archive.write_bytes(body)
    assert len(body) == manifest["size"], "the test must not change the length"

    path = tmp_path / "latest.json"
    path.write_bytes(feed(private, manifest))

    with pytest.raises(U.Untrusted, match="not the one that was published"):
        U.apply(config(public, path))
    assert not (live / "podcut" / "evil.py").exists()
    assert (live / "podcut" / "server.py").read_text() == "# old server\n"


def test_a_zip_of_the_wrong_length_is_refused_before_it_is_hashed(
    tmp_path, keys, live
):
    """The cheap check, kept separate so neither can hide the other failing."""
    private, public = keys
    archive = tmp_path / "PodcastEditor-0.2.0.zip"
    release_zip(archive, "0.2.0")
    manifest = manifest_for(archive, "0.2.0")
    release_zip(archive, "0.2.0", extra={"podcut/evil.py": "import os\n"})
    path = tmp_path / "latest.json"
    path.write_bytes(feed(private, manifest))

    with pytest.raises(U.Untrusted, match="wrong size"):
        U.apply(config(public, path))


def test_a_signed_manifest_cannot_lie_about_what_is_inside(tmp_path, keys, live):
    """A manifest saying 0.9.0 may not ship the contents of 0.1.0.

    Without this, a replayed old zip under a new version number would install
    and then claim to be up to date forever.
    """
    private, public = keys
    archive = tmp_path / "PodcastEditor-0.9.0.zip"
    # The zip's top-level folder says 0.9.0, but the code inside says 0.1.0.
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("PodcastEditor-0.9.0/podcut/__init__.py", '__version__ = "0.1.0"\n')
        zf.writestr("PodcastEditor-0.9.0/requirements.lock", "numpy==2.0.0\n")
    path = tmp_path / "latest.json"
    path.write_bytes(feed(private, manifest_for(archive, "0.9.0")))

    with pytest.raises(U.Untrusted):
        U.apply(config(public, path))


# ------------------------------------------------------------- the archive


def test_a_zip_that_writes_outside_its_folder_is_refused(tmp_path, keys, live):
    private, public = keys
    archive = tmp_path / "PodcastEditor-0.2.0.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("PodcastEditor-0.2.0/podcut/__init__.py", '__version__ = "0.2.0"\n')
        zf.writestr("PodcastEditor-0.2.0/requirements.lock", "numpy==2.0.0\n")
        zf.writestr("../../../../../../tmp/escaped", "pwned\n")
    path = tmp_path / "latest.json"
    path.write_bytes(feed(private, manifest_for(archive, "0.2.0")))

    with pytest.raises(U.Untrusted):
        U.apply(config(public, path))


def test_a_zip_with_contents_somewhere_else_is_refused(tmp_path, keys, live):
    """Everything has to be under the folder the signed version names."""
    _, public = keys
    path = publish(tmp_path, keys, "0.2.0", zip_kwargs={"top": "somethingelse"})
    with pytest.raises(U.Untrusted):
        U.apply(config(public, path))


def test_a_symlink_in_the_archive_is_refused(tmp_path, keys, live):
    """Otherwise an "update" is a way to make the app read any file on the Mac."""
    private, public = keys
    archive = tmp_path / "PodcastEditor-0.2.0.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("PodcastEditor-0.2.0/podcut/__init__.py", '__version__ = "0.2.0"\n')
        zf.writestr("PodcastEditor-0.2.0/requirements.lock", "numpy==2.0.0\n")
        info = zipfile.ZipInfo("PodcastEditor-0.2.0/podcut/link.py")
        info.create_system = 3
        info.external_attr = (0o120777 << 16)          # S_IFLNK
        zf.writestr(info, "/etc/passwd")
    path = tmp_path / "latest.json"
    path.write_bytes(feed(private, manifest_for(archive, "0.2.0")))

    with pytest.raises(U.Untrusted):
        U.apply(config(public, path))


def test_a_zip_bomb_is_refused(tmp_path, keys, live, monkeypatch):
    monkeypatch.setattr(U, "MAX_UNPACKED_BYTES", 4096)
    private, public = keys
    archive = tmp_path / "PodcastEditor-0.2.0.zip"
    release_zip(archive, "0.2.0", extra={"podcut/big.py": "x" * 200_000})
    path = tmp_path / "latest.json"
    path.write_bytes(feed(private, manifest_for(archive, "0.2.0")))

    with pytest.raises(U.Untrusted):
        U.apply(config(public, path))


def test_a_download_bigger_than_the_cap_is_refused(tmp_path, keys, live, monkeypatch):
    monkeypatch.setattr(U, "MAX_ZIP_BYTES", 256)
    _, public = keys
    path = publish(tmp_path, keys, "0.2.0")
    with pytest.raises(U.UpdateError):
        U.apply(config(public, path))


# ------------------------------------------------------------- what it spares


def test_an_update_never_touches_his_work_or_his_key(tmp_path, keys, live):
    """The replaceable list is an allow-list for exactly this reason."""
    _, public = keys
    U.apply(config(public, publish(tmp_path, keys, "0.2.0")))

    assert (live / ".env").read_text() == "ANTHROPIC_API_KEY=sk-ant-secret\n"
    assert (live / "Episodes" / "show.podcut").read_text() == "his work\n"
    assert (live / ".venv" / "bin" / "python").is_file()


def test_an_update_that_changes_the_packages_is_refused(tmp_path, keys, live):
    """It would be installing dependencies for the interpreter running it."""
    _, public = keys
    path = publish(tmp_path, keys, "0.2.0",
                   zip_kwargs={"requirements": "numpy==2.0.0\nsomething-new==1.0\n"})
    with pytest.raises(U.UpdateError, match="packages"):
        U.apply(config(public, path))
    assert (live / "podcut" / "server.py").read_text() == "# old server\n"


def test_a_version_marked_needs_installer_is_announced_but_not_applied(
    tmp_path, keys, live
):
    _, public = keys
    path = publish(tmp_path, keys, "0.2.0", needs_installer=True)

    status = U.check(config(public, path))
    assert status.available and status.needs_installer and not status.can_apply
    with pytest.raises(U.UpdateError, match="installer"):
        U.apply(config(public, path))


def test_a_failed_swap_puts_everything_back(tmp_path, keys, live, monkeypatch):
    """Half an update is the one outcome worse than no update."""
    _, public = keys
    path = publish(tmp_path, keys, "0.2.0")

    real_move = U.shutil.move
    calls = {"n": 0}

    def explode(src, dst):
        calls["n"] += 1
        if calls["n"] == 4:                 # mid-swap, after podcut moved
            raise OSError("the disk filled up")
        return real_move(src, dst)

    monkeypatch.setattr(U.shutil, "move", explode)
    with pytest.raises(OSError):
        U.apply(config(public, path))

    assert (live / "podcut" / "server.py").read_text() == "# old server\n"
    assert (live / "podcut" / "__init__.py").read_text() == '__version__ = "0.1.0"\n'
    assert (live / "requirements.lock").read_text() == "numpy==2.0.0\n"


def test_nothing_is_left_behind_in_the_parent_folder(tmp_path, keys, live):
    """The staging folder is a sibling of the app, so it has to be cleaned up."""
    _, public = keys
    before = set(p.name for p in live.parent.iterdir())
    U.apply(config(public, publish(tmp_path, keys, "0.2.0")))
    after = set(p.name for p in live.parent.iterdir())
    assert not {n for n in after - before if n.startswith("podcut-update-")}


# ------------------------------------------------------------- transport


def test_http_is_refused_even_when_the_signature_would_be_valid(keys, live):
    _, public = keys
    cfg = U.UpdateConfig(feed_url="http://example.com/latest.json", public_key=public)
    with pytest.raises(U.Untrusted, match="https"):
        U.apply(cfg)


def test_the_updater_has_root_certificates_to_verify_against():
    """Without these every https fetch fails, and the failure is invisible.

    A python.org Python -- which install.sh fetches when the Mac has none new
    enough -- ships no root certificates, so `create_default_context()` alone
    raises CERTIFICATE_VERIFY_FAILED on every URL. The update check swallows
    network errors on purpose, so the symptom is not an error: it is an app
    that simply never finds an update, for as long as it is installed. This
    shipped broken once and was caught by trying it against the real URL
    rather than by any test, which is why there is now a test.
    """
    assert U.trust().get_ca_certs(), "no root certificates: https will never verify"


def test_a_check_that_cannot_reach_the_server_is_quiet(keys, live):
    """This runs at launch. A flat wifi must not produce an error on screen."""
    _, public = keys
    cfg = U.UpdateConfig(
        feed_url="https://podcast-editor.invalid/latest.json", public_key=public
    )
    status = U.check(cfg)
    assert not status.available and status.problem and status.current == "0.1.0"


def test_an_unconfigured_copy_says_nothing(live):
    """A build with no key baked in must not nag, and must not error."""
    blank = U.UpdateConfig(public_key=U.PLACEHOLDER_KEY)
    assert not blank.configured()
    assert not U.check(blank).available

    unset = U.UpdateConfig(feed_url="https://example.invalid/x/latest.json")
    assert not unset.configured()


def test_this_build_is_configured():
    """The shipped build has a real key and a real feed, not the placeholders.

    Worth asserting: the failure mode is silent. A release that went out with
    the zeros still works perfectly, it just never offers an update, and
    nobody finds out until a fix is needed and does not arrive.
    """
    cfg = U.UpdateConfig()
    assert cfg.configured()
    assert cfg.public_key != U.PLACEHOLDER_KEY and len(cfg.public_key) == 64
    assert cfg.feed_url.startswith("https://")


def test_updates_can_be_switched_off(live):
    cfg = U.UpdateConfig.from_env({"PODCUT_UPDATE_ENABLED": "0"})
    assert not cfg.enabled
    assert not U.check(cfg).available


# ------------------------------------------------------------- the checkout


def test_a_source_checkout_refuses_to_update_itself(tmp_path, keys, monkeypatch):
    """It would replace a git tree with a release zip and lose any work in it."""
    monkeypatch.delenv("PODCUT_UPDATE_ALLOW_INSECURE", raising=False)
    checkout = tmp_path / "checkout"
    (checkout / ".git").mkdir(parents=True)
    (checkout / "podcut").mkdir()
    monkeypatch.setattr(U, "__file__", str(checkout / "podcut" / "update.py"))
    assert U.home_dir() is None

    _, public = keys
    with pytest.raises(U.UpdateError, match="checkout"):
        U.apply(config(public, publish(tmp_path, keys, "0.2.0")))


# ------------------------------------------------------------- the marker


def test_the_marker_is_written_on_success_and_read_once(tmp_path, keys, live):
    _, public = keys
    U.apply(config(public, publish(tmp_path, keys, "0.2.0")))

    assert (live / ".update-applied").read_text() == "0.2.0"
    assert U.take_applied() == "0.2.0"
    assert U.take_applied() == ""          # consumed, so the window says it once


# ------------------------------------------------------------- the endpoints


@pytest.fixture
def client(tmp_path, monkeypatch):
    """The real app, with a projects root of its own and no Keychain access."""
    from fastapi.testclient import TestClient

    from podcut.credentials import Credentials, FileStore
    from podcut.server import create_app

    monkeypatch.setenv("PODCUT_UPDATE_ENABLED", "0")
    projects = tmp_path / "projects"
    projects.mkdir()
    store = Credentials(store=FileStore(tmp_path / "key"))
    return TestClient(create_app(projects, credentials=store))


def test_the_window_is_told_there_is_nothing_to_offer(client):
    with client:
        body = client.get("/api/update").json()
    assert body["available"] is False
    assert body["current"] == U.current_version()
    assert body["checking"] is False


def test_the_window_is_told_about_a_new_version(client, tmp_path, keys, live,
                                                monkeypatch):
    _, public = keys
    path = publish(tmp_path, keys, "0.2.0")
    monkeypatch.setenv("PODCUT_UPDATE_ENABLED", "1")
    monkeypatch.setenv("PODCUT_UPDATE_URL", path.resolve().as_uri())
    monkeypatch.setenv("PODCUT_UPDATE_KEY", public)
    monkeypatch.setenv("PODCUT_UPDATE_ALLOW_INSECURE", "1")
    monkeypatch.setattr(U, "current_version", lambda: "0.1.0")

    with client:
        for _ in range(50):                      # the check runs on a thread
            body = client.get("/api/update").json()
            if not body["checking"]:
                break
    assert body["available"] is True
    assert body["version"] == "0.2.0"
    assert body["notes"] == "Faster import."
    assert body["can_apply"] is True


def test_applying_through_the_api_installs_it(client, tmp_path, keys, live,
                                              monkeypatch):
    _, public = keys
    path = publish(tmp_path, keys, "0.2.0")
    monkeypatch.setenv("PODCUT_UPDATE_ENABLED", "1")
    monkeypatch.setenv("PODCUT_UPDATE_URL", path.resolve().as_uri())
    monkeypatch.setenv("PODCUT_UPDATE_KEY", public)
    monkeypatch.setenv("PODCUT_UPDATE_ALLOW_INSECURE", "1")
    monkeypatch.setattr(U, "current_version", lambda: "0.1.0")

    with client:
        body = client.post("/api/update").json()
    assert body["ok"] and body["version"] == "0.2.0"
    assert (live / "podcut" / "server.py").read_text() == "# new server\n"


def test_an_unsigned_update_through_the_api_is_a_409_and_says_why(
    client, tmp_path, keys, live, monkeypatch
):
    """The page shows this message verbatim, so it has to read as an answer."""
    attacker = ed25519.Ed25519PrivateKey.generate()
    archive = tmp_path / "PodcastEditor-0.2.0.zip"
    release_zip(archive, "0.2.0")
    path = tmp_path / "latest.json"
    path.write_bytes(feed(attacker, manifest_for(archive, "0.2.0")))

    _, public = keys
    monkeypatch.setenv("PODCUT_UPDATE_ENABLED", "1")
    monkeypatch.setenv("PODCUT_UPDATE_URL", path.resolve().as_uri())
    monkeypatch.setenv("PODCUT_UPDATE_KEY", public)
    monkeypatch.setenv("PODCUT_UPDATE_ALLOW_INSECURE", "1")
    monkeypatch.setattr(U, "current_version", lambda: "0.1.0")

    with client:
        response = client.post("/api/update")
    assert response.status_code == 409
    assert "not published by whoever set up this app" in response.json()["error"]
    assert (live / "podcut" / "server.py").read_text() == "# old server\n"


def test_the_window_is_told_once_that_it_reopened_because_of_an_update(
    client, live, monkeypatch
):
    (live / ".update-applied").write_text("0.2.0")
    with client:
        first = client.get("/api/update").json()
        second = client.get("/api/update").json()
    assert first["just_updated"] == "0.2.0"
    assert second["just_updated"] == ""
    assert not (live / ".update-applied").exists()


def test_restarting_is_refused_when_there_is_no_app_to_restart(client, monkeypatch):
    """Run from a Terminal there is no bundle, and the message has to say so."""
    monkeypatch.setattr(U, "restart_command", lambda: None)
    with client:
        response = client.post("/api/update/restart")
    assert response.status_code == 409
    assert "open Podcast Editor again" in response.json()["error"]
