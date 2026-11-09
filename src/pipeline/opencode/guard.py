"""Own the native process group even if the outer ACP process disappears.

Executed as a separate, trusted Python program; no preexec_fn is used in the
threaded ACP server. All native/MCP children inherit this fresh process group.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading


def main():
    if len(sys.argv) < 3:
        return 2
    expected_parent = int(sys.argv[1])
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *args: stop.set())
    signal.signal(signal.SIGINT, lambda *args: stop.set())
    if os.getppid() != expected_parent:
        return 1
    process = subprocess.Popen(sys.argv[2:], stdin=subprocess.DEVNULL)
    try:
        while process.poll() is None and not stop.wait(0.1):
            if os.getppid() != expected_parent:
                break
    finally:
        # This process is the group leader. Keep it alive through graceful
        # teardown so the group id cannot be reused while we escalate.
        os.killpg(os.getpgrp(), signal.SIGTERM)
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass
        # Also removes any remaining MCP descendants. Killing this guard is
        # intentional; its parent observes completion through wait/poll.
        os.killpg(os.getpgrp(), signal.SIGKILL)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
