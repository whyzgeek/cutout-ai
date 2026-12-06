"""The egress proxy (R9.2): a delegate's harness reaches the internet only through it, never the host, the
LAN or loopback.

An HTTP(S) proxy served by the hub on a bridge into each delegate container (`HTTPS_PROXY`). It handles
CONNECT (HTTPS) and plain absolute-URI HTTP requests. It resolves each name itself and refuses it if any
answer isn't a public address (private, loopback, link-local, site-local, reserved, multicast, unspecified,
and IPv4 inside IPv6 forms that aren't public), or is one of this machine's own addresses (any interface, so
the host is refused even on a public address). It then connects to the exact address it checked, so a second
DNS answer can't redirect it (no rebinding window). Ports are 1 to 65535. Connections are limited per hub, and
`Proxy-*` headers never go upstream.

Each decision is one line in `.cutout/log/egress.log`, capped in size; the log holds host addresses, so it
stays in the project state. From the M0 spike (check 2a).
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import itertools
import re
import socket
import time
from pathlib import Path
from urllib.parse import urlsplit

from cutout.delegates.guest_bridge import splice

HEAD_TIMEOUT = 30.0
HEAD_LIMIT = 16384  # bytes of request head
RESOLVE_TIMEOUT = 10.0
CONNECT_TIMEOUT = 15.0
WRITE_TIMEOUT = 15.0
MAX_CONNECTIONS = 64  # at once, for all of a hub's delegates
LOG_LIMIT = 5_000_000  # bytes; later decisions aren't logged
NAT64 = ipaddress.ip_network("64:ff9b::/96")
PORT = re.compile(r"^[0-9]{1,5}$")
Address = ipaddress.IPv4Address | ipaddress.IPv6Address


def _blocked(a: Address) -> bool:
    return (
        not a.is_global
        or a.is_private
        or a.is_loopback
        or a.is_link_local
        or a.is_multicast
        or a.is_reserved
        or a.is_unspecified
        or (isinstance(a, ipaddress.IPv6Address) and a.is_site_local)
    )


def public(ip: str, own: set[str] | frozenset[str] = frozenset()) -> bool:
    """Whether an address is on the public internet and isn't one of `own` (this machine's), looking inside
    IPv6 forms that carry an IPv4 address."""
    return not any(_blocked(x) or str(x) in own for x in _forms(ip))


def _forms(ip: str) -> list[Address]:
    """An address and every IPv4 address an IPv6 form of it carries (mapped, 6to4, Teredo, NAT64)."""
    a: Address = ipaddress.ip_address(ip.split("%")[0])
    inner: list[Address] = [a]
    if isinstance(a, ipaddress.IPv6Address):
        if a.ipv4_mapped is not None:
            inner.append(a.ipv4_mapped)
        if a.sixtofour is not None:
            inner.append(a.sixtofour)
        if a.teredo is not None:
            inner.extend(a.teredo)
        if a in NAT64:
            inner.append(ipaddress.IPv4Address(int(a) & 0xFFFFFFFF))
    return inner


def own_addresses() -> set[str]:
    """This machine's addresses on every interface (Linux), so the host is refused even on a public one."""
    found: set[str] = set()
    with contextlib.suppress(OSError):  # IPv4: the kernel's local routes
        lines = Path("/proc/net/fib_trie").read_text().splitlines()
        for before, line in itertools.pairwise(lines):
            if "/32 host LOCAL" in line:
                found.add(before.strip().split()[-1])
    with contextlib.suppress(OSError, ValueError):  # IPv6
        for line in Path("/proc/net/if_inet6").read_text().splitlines():
            found.add(str(ipaddress.IPv6Address(int(line.split()[0], 16))))
    return found


class Egress:
    def __init__(self, log: Path) -> None:
        self.log = log
        self.slots = asyncio.Semaphore(MAX_CONNECTIONS)
        self.own = own_addresses()

    async def handle(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        if self.slots.locked():
            await _answer(w, b"503 Service Unavailable")
            return
        async with self.slots:
            await self._handle(r, w)

    async def _handle(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), HEAD_TIMEOUT)
            if len(head) > HEAD_LIMIT:
                raise ValueError("head too long")
            method, target, _ = head.split(b"\r\n", 1)[0].decode("latin-1").split(" ", 2)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError, ValueError, OSError):
            w.close()
            return
        parsed = _target(method, target)
        if parsed is None:
            self._note("BAD", method, target, "")
            await _answer(w, b"400 Bad Request")
            return
        host, port, path = parsed
        ip = await self._resolve(host, port)
        if ip is None:
            self._note("DENY", method, f"{host}:{port}", "")
            await _answer(w, b"403 Forbidden")
            return
        try:
            ur, uw = await asyncio.wait_for(asyncio.open_connection(ip, port), CONNECT_TIMEOUT)
        except (OSError, TimeoutError, OverflowError):
            await _answer(w, b"502 Bad Gateway")
            return
        self._note("ALLOW", method, f"{host}:{port}", ip)
        try:
            if method == "CONNECT":
                w.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await asyncio.wait_for(w.drain(), WRITE_TIMEOUT)
            else:
                uw.write(_forwarded(head, target, path))
                await asyncio.wait_for(uw.drain(), WRITE_TIMEOUT)
        except (OSError, TimeoutError):
            w.close()
            uw.close()
            return
        await splice(r, w, ur, uw)

    async def _resolve(self, host: str, port: int) -> str | None:
        """The address to connect to, or None: a name is refused if any of its answers isn't public or is
        this machine's own."""
        try:
            infos = await asyncio.wait_for(
                asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM), RESOLVE_TIMEOUT
            )
        except (OSError, TimeoutError, UnicodeError, ValueError):
            return None
        ips = [str(i[4][0]) for i in infos]
        if not ips or not all(public(ip, self.own) for ip in ips):
            return None
        return ips[0]

    def _note(self, decision: str, method: str, target: str, ip: str) -> None:
        line = f"{decision} {method} {target}{f' -> {ip}' if ip else ''}"
        line = "".join(c if c.isprintable() else "?" for c in line)[:500]  # no forged lines
        with contextlib.suppress(OSError):
            self.log.parent.mkdir(parents=True, exist_ok=True)
            if self.log.exists() and self.log.stat().st_size > LOG_LIMIT:
                return
            with self.log.open("a") as f:
                f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {line}\n")


def _target(method: str, target: str) -> tuple[str, int, str] | None:
    """(host, port, path) of a request, or None unless it's a well-formed CONNECT or absolute HTTP URI."""
    if method == "CONNECT":
        hostport, path, default = target, "", ""
    else:
        try:
            u = urlsplit(target)
        except ValueError:
            return None
        if u.scheme != "http" or "@" in u.netloc:
            return None
        hostport, default = u.netloc, "80"
        path = (u.path or "/") + (f"?{u.query}" if u.query else "")
    if hostport.startswith("["):  # an IPv6 literal
        host, _, rest = hostport[1:].partition("]")
        port_text = rest[1:] if rest.startswith(":") else (default if not rest else "x")
    else:
        host, _, port_text = hostport.partition(":")
        port_text = port_text or default
    if not host or not PORT.match(port_text) or not 1 <= int(port_text) <= 65535:
        return None
    return host, int(port_text), path


def _forwarded(head: bytes, target: str, path: str) -> bytes:
    """A plain HTTP request as it goes upstream: the path, not the absolute URI; no `Proxy-*` headers."""
    first, _, rest = head.partition(b"\r\n")
    lines = [first.replace(target.encode("latin-1"), path.encode("latin-1"), 1)]
    lines += [h for h in rest.split(b"\r\n") if not h.lower().startswith(b"proxy-")]
    return b"\r\n".join(lines)


async def _answer(w: asyncio.StreamWriter, status: bytes) -> None:
    with contextlib.suppress(OSError, TimeoutError):
        w.write(b"HTTP/1.1 " + status + b"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await asyncio.wait_for(w.drain(), WRITE_TIMEOUT)
    w.close()
