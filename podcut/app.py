"""The Mac window.

A real window (WKWebView via pywebview) around the local server. There is no
browser, no terminal and no URL to type: double-click the app and it opens.

The server listens on 127.0.0.1 on a port the OS hands out, and only this
window talks to it.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.request import urlopen

WINDOW_TITLE = "Podcast Editor"

#: What the Open dialog offers. The same list the import endpoint checks
#: against, so the dialog and drag-and-drop cannot disagree.
from .audio import AUDIO_SUFFIXES  # noqa: E402

AUDIO_PATTERN = ";".join(f"*{suffix}" for suffix in sorted(AUDIO_SUFFIXES))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(url: str, timeout: float = 25.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urlopen(url, timeout=1) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(0.12)
    return False


class Bridge:
    """What the page may ask the Mac to do. Deliberately two things."""

    def __init__(self, projects_root: Path):
        self.projects_root = projects_root
        self.window = None

    def pick_audio(self) -> str | None:
        """The real macOS open dialog, so we get a path and not just bytes."""
        import webview

        result = self.window.create_file_dialog(
            webview.OPEN_DIALOG,
            allow_multiple=False,
            file_types=(f"Audio files ({AUDIO_PATTERN})",),
        )
        if not result:
            return None
        return result[0] if isinstance(result, (list, tuple)) else str(result)

    CONSOLE_URL = "https://console.anthropic.com/settings/keys"

    def open_console(self) -> bool:
        """Open the page where API keys are made, in the real browser.

        Deliberately takes no argument: the page cannot ask the Mac to open an
        arbitrary URL, only this one.
        """
        subprocess.run(["open", self.CONSOLE_URL], check=False)
        return True

    def reveal(self, project: str, filename: str) -> bool:
        """Show a finished file in the Finder."""
        path = (self.projects_root / Path(project).name / "exports" / Path(filename).name)
        if not path.exists():
            return False
        subprocess.run(["open", "-R", str(path)], check=False)
        return True


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv

    # Same .env the CLI reads, so a key set once works from both. The .app's
    # launcher does this too; doing it here as well covers `podcut-app` typed
    # into a Terminal, and setdefault means neither overrides the other.
    from .cli import load_dotenv

    for candidate in (Path.cwd() / ".env", Path(__file__).resolve().parent.parent / ".env"):
        if candidate.is_file():
            load_dotenv(candidate)
            break

    try:
        import uvicorn
        import webview
    except ImportError as exc:
        print(
            f"The window needs pywebview and uvicorn ({exc.name} is missing).\n"
            'Run:  pip install -e ".[app]"',
            file=sys.stderr,
        )
        return 1

    from .server import create_app

    projects_root = Path(
        os.environ.get("PODCUT_PROJECTS") or (Path.home() / "Podcast Editor")
    ).expanduser()
    projects_root.mkdir(parents=True, exist_ok=True)

    port = free_port()
    app = create_app(projects_root)
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning",
                            access_log=False)
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, daemon=True, name="podcut-server").start()

    base = f"http://127.0.0.1:{port}"
    if not wait_for(f"{base}/api/health"):
        print("The editor's engine did not start. Run `podcut doctor` for why.",
              file=sys.stderr)
        return 1

    bridge = Bridge(projects_root)
    url = base
    if argv:
        # `podcut-app <name>` opens straight into a project.
        url = f"{base}/?open={argv[0]}"

    window = webview.create_window(
        WINDOW_TITLE, url,
        js_api=bridge,
        width=1060, height=760, min_size=(880, 540),
        text_select=True,          # the whole interface is selecting words
    )
    bridge.window = window

    try:
        webview.start(gui="cocoa" if sys.platform == "darwin" else None)
    finally:
        server.should_exit = True
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
