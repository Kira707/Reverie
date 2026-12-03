"""Python process observations for the local development sandbox."""

import os
import sys
import unittest
from pathlib import Path


def install():
    root = Path(os.environ["REVERIE_EVAL_ROOT"]).resolve()
    python_roots = [Path(p).resolve() for p in {sys.base_prefix, sys.prefix}]

    def allowed(value, *, writing=False):
        if isinstance(value, int):
            return
        if value in (None, os.devnull):
            return
        path = Path(os.fsdecode(value)).resolve()
        if path.is_relative_to(root):
            return
        if not writing and any(path.is_relative_to(prefix) for prefix in python_roots):
            return
        raise PermissionError("Path outside the isolated fixture")

    def audit(event, args):
        if event.startswith("socket.") or event in {"subprocess.Popen", "os.system", "os.posix_spawn"}:
            raise PermissionError("Network and child process creation are disabled in the fixture")
        if event == "open":
            flags = args[2]
            allowed(args[0], writing=bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)))
        elif event in {"os.remove", "os.rmdir", "os.mkdir", "os.chmod"}:
            allowed(args[0], writing=True)
        elif event in {"os.rename", "os.link", "os.symlink"}:
            for value in args[:2]:
                allowed(value, writing=True)

    add_success = unittest.TestResult.addSuccess

    def record_success(result, test):
        print("EXPERIENCE_TEST_ID " + test.id(), file=sys.stderr)
        return add_success(result, test)

    unittest.TestResult.addSuccess = record_success
    sys.addaudithook(audit)


if "REVERIE_EVAL_ROOT" in os.environ:
    install()

