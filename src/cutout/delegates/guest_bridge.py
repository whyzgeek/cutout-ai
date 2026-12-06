"""Runs inside a delegate's container: listen on <ip>:<port> and forward to a mounted Unix socket.

usage: python3 guest_bridge.py [--ready <file>] <socket-path>:<ip>:<port> [...]   (<ip> is a loopback address)
With --ready, the file is created once every listener is up. Standard library only, so any image with python3
works.
"""

import asyncio
import sys
from pathlib import Path

IDLE = 7200


async def pipe(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
    """Copy one direction. On EOF pass the half-close on (the other direction may still be answering)."""
    try:
        while data := await asyncio.wait_for(r.read(65536), IDLE):
            w.write(data)
            await w.drain()
        if w.can_write_eof():
            w.write_eof()
    except (TimeoutError, ConnectionError, OSError):
        w.close()


async def splice(
    r1: asyncio.StreamReader, w1: asyncio.StreamWriter, r2: asyncio.StreamReader, w2: asyncio.StreamWriter
) -> None:
    try:
        await asyncio.gather(pipe(r1, w2), pipe(r2, w1))
    finally:
        w1.close()
        w2.close()


def handler(sock: str):  # type: ignore[no-untyped-def]
    async def handle(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        try:
            ur, uw = await asyncio.wait_for(asyncio.open_unix_connection(sock), 10)
        except (OSError, TimeoutError):
            w.close()
            return
        await splice(r, w, ur, uw)

    return handle


async def main(args: list[str]) -> None:
    ready = None
    if args[:1] == ["--ready"]:
        ready, args = Path(args[1]), args[2:]
    servers = []
    for spec in args:
        sock, ip, port = spec.rsplit(":", 2)
        servers.append(await asyncio.start_server(handler(sock), ip, int(port)))
    if ready is not None:
        ready.touch()
    await asyncio.gather(*(s.serve_forever() for s in servers))


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
