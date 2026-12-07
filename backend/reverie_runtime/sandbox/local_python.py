"""Trusted bootstrap for Python scripts in the local development sandbox."""

import os
import runpy
import stat
import sys
from pathlib import Path

_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC
_MUTATIONS = {
    "os.mkdir": 2, "os.remove": 1, "os.rmdir": 1, "os.chmod": 2,
    "os.chown": 3, "os.utime": 3, "os.truncate": None, "os.mkfifo": 2, "os.mknod": 3,
}
_DENIED_OPERATIONS = {
    "os.system", "os.exec", "os.spawn", "os.posix_spawn", "os.startfile", "os.startfile/2", "subprocess.Popen",
}


class SandboxPathError(PermissionError):
    pass


def _guard_paths(root: Path) -> None:
    def deny(event: str) -> None:
        raise SandboxPathError(
            f"Sandbox path boundary: {event} denied. Write only inside the workspace and omit host .env files."
        )

    def check(event: str, raw_path, *, write: bool, dir_fd=None, file_contents: bool = False) -> None:
        if isinstance(raw_path, int) and not write:
            return  # Wrapping an already-open descriptor does not open a new path.
        if isinstance(raw_path, int):
            deny(event)
        path = Path(os.fsdecode(raw_path))
        if dir_fd not in (None, -1) and not path.is_absolute():
            # Linux's fd-relative operations (including shutil.rmtree) need the actual base path.
            try:
                path = Path(os.readlink(f"/proc/self/fd/{dir_fd}")) / path
            except OSError:
                deny(event)
        try:
            resolved = path.resolve()
        except (OSError, ValueError, RuntimeError):
            if write or _env_path(path):
                deny(event)
            return  # Let the interpreter report ordinary read errors.
        if resolved.is_relative_to(root):
            if file_contents:
                try:
                    info = resolved.stat()
                except FileNotFoundError:
                    return
                if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
                    deny(event)
        elif (write or _env_path(path) or _env_path(resolved)
              or (event == "open" and os.open in os.supports_dir_fd and resolved.is_dir())):
            deny(event)

    def audit(event: str, args: tuple) -> None:
        if event == "open":
            path, _, flags = args
            writing = bool(flags & _WRITE_FLAGS)
            check(event, path, write=writing, file_contents=writing)
        elif event in {"os.rename", "os.link"}:
            source, target, src_fd, dst_fd = args
            check(event, source, write=True, dir_fd=src_fd)
            check(event, target, write=True, dir_fd=dst_fd)
        elif event == "os.symlink":
            # The source is interpreted relative to the link's parent. Keep link creation out of local scripts.
            deny(event)
        elif event == "shutil.rmtree":
            check(event, args[0], write=True, dir_fd=args[1])
        elif event == "shutil.copyfile":
            check(event, args[0], write=False)
            check(event, args[1], write=True, file_contents=True)
        elif event in _MUTATIONS:
            fd_index = _MUTATIONS[event]
            check(event, args[0], write=True, dir_fd=args[fd_index] if fd_index is not None else None,
                  file_contents=event in {"os.chmod", "os.chown", "os.truncate", "os.utime"})
        elif event == "sqlite3.connect" and args[0] != ":memory:":
            # SQLite opens files natively, including adjacent journals. Only plain paths are supported here.
            if os.fsdecode(args[0]).startswith("file:"):
                deny(event)
            check(event, args[0], write=True, file_contents=True)
        elif event in _DENIED_OPERATIONS:
            deny(event)

    sys.addaudithook(audit)


def _env_path(path: Path) -> bool:
    return any(part.rstrip(" .").casefold().startswith(".env") for part in path.parts)


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve()
    script = Path(sys.argv[2])
    sys.argv = [str(script)]
    _guard_paths(root)
    sys.path.insert(0, str(script.parent))
    try:
        runpy.run_path(str(script), run_name="__main__")
    except SandboxPathError as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
