"""Length-prefixed JSON messages for the sandbox connection."""

import asyncio
import json
from typing import Any

MAX_FRAME_BYTES = 4 * 1024 * 1024


class FrameError(ValueError):
    pass


async def read_frame(reader: asyncio.StreamReader) -> dict[str, Any]:
    try:
        header = await reader.readexactly(4)
        size = int.from_bytes(header, "big")
        if not 0 < size <= MAX_FRAME_BYTES:
            raise FrameError("Invalid sandbox frame length")
        body = await reader.readexactly(size)
    except asyncio.IncompleteReadError as exc:
        raise FrameError("Incomplete sandbox frame") from exc
    try:
        payload = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise FrameError("Invalid sandbox JSON") from exc
    if not isinstance(payload, dict):
        raise FrameError("Sandbox frame must contain a JSON object")
    return payload


async def write_frame(writer: asyncio.StreamWriter, payload: dict[str, Any]) -> None:
    body = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    if not 0 < len(body) <= MAX_FRAME_BYTES:
        raise FrameError("Sandbox frame exceeds 4 MiB")
    writer.write(len(body).to_bytes(4, "big") + body)
    await writer.drain()
