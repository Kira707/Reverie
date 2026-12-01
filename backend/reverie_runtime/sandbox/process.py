"""Bounded subprocess output collection and process-group cleanup."""

from __future__ import annotations

import asyncio
import codecs
import os
import signal
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

if os.name == "nt":
    from .windows_job import CREATE_SUSPENDED, WindowsJob

MAX_OUTPUT_BYTES = 256 * 1024
_CHUNK_BYTES = 16 * 1024


class CancelSignal(Protocol):
    def is_set(self) -> bool: ...

    async def wait(self) -> Any: ...


@dataclass(slots=True)
class OutputPreview:
    head: bytes
    tail: bytes
    omitted: int

    def text(self, *, windows: bool = False) -> str:
        def decode(data: bytes, *, prefix: bool = False, suffix: bool = False) -> str:
            if suffix:
                offsets = range(4)
            else:
                offsets = range(1)
            for encoding in (("utf-8", "cp936", "gb18030") if windows else ("utf-8",)):
                for offset in offsets:
                    try:
                        return codecs.getincrementaldecoder(encoding)().decode(
                            data[offset:], final=not prefix
                        )
                    except UnicodeDecodeError:
                        if suffix and offset < len(data) and data[offset] & 0xC0 == 0x80:
                            continue
                        break
            return data.decode("utf-8", errors="replace")

        if not self.omitted:
            return decode(self.head + self.tail)
        return (
            f"{decode(self.head, prefix=True)}\n... [truncated {self.omitted} bytes]\n"
            f"{decode(self.tail, suffix=True)}"
        )


async def drain_preview(stream: asyncio.StreamReader) -> OutputPreview:
    half = MAX_OUTPUT_BYTES // 2
    head, tail = bytearray(), bytearray()
    size = 0
    while chunk := await stream.read(_CHUNK_BYTES):
        size += len(chunk)
        room = half - len(head)
        head.extend(chunk[:room])
        tail.extend(chunk[room:])
        if len(tail) > half:
            del tail[:-half]
    return OutputPreview(bytes(head), bytes(tail), size - len(head) - len(tail))


def windows_system_directory() -> Path:
    return Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"


def _kill_process_tree(proc: asyncio.subprocess.Process, *, process_group: bool) -> None:
    try:
        if process_group and os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        elif proc.returncode is None:
            proc.kill()
    except ProcessLookupError:
        pass


async def run_process(
    argv: list[str],
    *,
    timeout_s: float | None = None,
    process_group: bool = False,
    **kwargs: Any,
) -> tuple[int, OutputPreview, OutputPreview, bool]:
    """Drain both pipes concurrently. Cancellation always reaps a successfully started child."""
    job = WindowsJob() if process_group and os.name == "nt" else None
    if job is not None:
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | CREATE_SUSPENDED

    async def launch() -> asyncio.subprocess.Process:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            close_fds=True, **kwargs,
        )
        if job is not None:
            try:
                job.attach_and_resume(proc.pid)
            except OSError:
                await stop(proc, collect(proc))
                raise
        return proc

    async def stop(proc: asyncio.subprocess.Process, tasks: asyncio.Future) -> None:
        if job is not None:
            job.close()
        _kill_process_tree(proc, process_group=process_group)
        try:
            await asyncio.wait_for(asyncio.shield(tasks), timeout=0.5)
        except TimeoutError:
            # A detached descendant can retain a pipe in the dev fallback.
            for fd in (1, 2):
                pipe = proc._transport.get_pipe_transport(fd)
                if pipe is not None:
                    pipe.close()
            await tasks

    def collect(proc: asyncio.subprocess.Process) -> asyncio.Future:
        assert proc.stdout is not None and proc.stderr is not None
        return asyncio.gather(drain_preview(proc.stdout), drain_preview(proc.stderr), proc.wait())

    try:
        spawn = asyncio.create_task(launch())
        try:
            proc = await asyncio.shield(spawn)
        except asyncio.CancelledError:
            try:
                proc = await spawn
            except (OSError, ValueError):
                pass
            else:
                await stop(proc, collect(proc))
            raise

        output = collect(proc)
        try:
            done, _ = await asyncio.wait((output,), timeout=timeout_s)
            timed_out = not done
            if timed_out:
                await stop(proc, output)
            stdout, stderr, exit_code = output.result()
        except BaseException:
            await stop(proc, output)
            raise
        if process_group and os.name == "posix" and not timed_out:
            _kill_process_tree(proc, process_group=True)
        return (-9 if timed_out else exit_code), stdout, stderr, timed_out
    finally:
        if job is not None:
            job.close()
