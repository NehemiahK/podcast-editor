#!/usr/bin/env python3
"""The window's server on a fixed port, for looking at it in a browser.

The real app picks a free port and opens its own window; this is the same
server with a port I can point a browser at. Not part of the app.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import uvicorn

from podcut.credentials import Credentials, FileStore
from podcut.server import create_app

root = Path(__file__).resolve().parent.parent
app = create_app(root, Credentials(store=FileStore(root / ".review-key"), env={}))
uvicorn.run(app, host="127.0.0.1", port=8733, log_level="warning")
