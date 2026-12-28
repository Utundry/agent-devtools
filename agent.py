#!/usr/bin/env python3
import sys
from pathlib import Path

if __name__ == "__main__":
    # Lazy imports must not change a Gitless project's read-only snapshot.
    runtime = Path(__file__).resolve().parent
    project = runtime.parent.parent if runtime.parts[-2:] == ("devtools", "agent") else runtime
    if not (project / ".git").exists():
        sys.dont_write_bytecode = True

from agent_devtools.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
