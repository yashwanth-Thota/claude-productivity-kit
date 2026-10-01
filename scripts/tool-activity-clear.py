#!/usr/bin/env python3
from claude_home import CLAUDE_HOME
import pathlib

base = CLAUDE_HOME
(base / "tool-running.json").unlink(missing_ok=True)
# Permission was answered once the tool runs to completion — clear the alert too
(base / "permission-signal.json").unlink(missing_ok=True)
