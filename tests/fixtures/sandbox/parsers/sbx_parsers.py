"""Test parsers that run INSIDE the sandbox container (mounted read-only at /sandbox/code).

Each is ``parser(ParserInput) -> bytes``. They exist to prove the sandbox properties
(AC-2.5.2, AC-2.5.3): none of them is production code.
"""

from __future__ import annotations

import errno
import json
import os
import socket
import sys
import time
from pathlib import Path

from kras.sandbox import xml_safe
from kras.sandbox.limits import ParserInput


def echo(inp: ParserInput) -> bytes:
    """Return the (decompressed) input unchanged."""
    with inp.open() as fh:
        return fh.read()


def xml_titles(inp: ParserInput) -> bytes:
    """Safe-XML parse; one line per ArticleTitle."""
    titles = []
    with inp.open() as fh:
        for _, el in xml_safe.iterparse(fh):
            if el.tag == "ArticleTitle":
                titles.append("".join(el.itertext()))
                el.clear()
    return "\n".join(titles).encode("utf-8")


def read_all_members(inp: ParserInput) -> bytes:
    """Read every zip member to the end, return the byte total."""
    total = 0
    for name in inp.members():
        with inp.open_member(name) as fh:
            while chunk := fh.read(65536):
                total += len(chunk)
    return str(total).encode()


def connect_out(inp: ParserInput) -> bytes:
    """Try to connect to a documentation-range address (never routed); must fail offline."""
    del inp
    sock = socket.create_connection(("192.0.2.1", 80), timeout=3)
    sock.close()
    return b"CONNECTED"  # reaching this line means the sandbox has network access


def resolve_out(inp: ParserInput) -> bytes:
    """Try a DNS lookup; must fail offline."""
    del inp
    socket.getaddrinfo("example.com", 443)
    return b"RESOLVED"


def network_probe(inp: ParserInput) -> bytes:
    """Report what the network looks like from inside, without failing."""
    del inp
    # Unconfigured kernel tunnel devices (gre0, ...) may be listed but are down: only
    # interfaces that are UP (IFF_UP, bit 0 of the flags) could carry traffic.
    up = []
    for entry in sorted(Path("/sys/class/net").iterdir()):
        flags = entry / "flags"  # bonding_masters and the like are plain files
        if flags.is_file() and int(flags.read_text(), 16) & 1:
            up.append(entry.name)
    report: dict[str, object] = {"up_interfaces": up}
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    client = socket.create_connection(server.getsockname(), timeout=3)
    client.close()
    server.close()
    report["loopback_connect"] = "ok"
    try:
        socket.create_connection(("192.0.2.1", 80), timeout=3).close()
        report["external_connect"] = "ok"
    except OSError as exc:
        report["external_connect"] = errno.errorcode.get(
            exc.errno or 0, type(exc).__name__
        )
    try:
        socket.getaddrinfo("example.com", 443)
        report["dns"] = "ok"
    except OSError:
        report["dns"] = "failed"
    return json.dumps(report, sort_keys=True).encode()


def write_root(inp: ParserInput) -> bytes:
    """Try to write to the read-only root file system; report the errno."""
    del inp
    try:
        with open("/sandbox/probe", "wb") as fh:
            fh.write(b"x")
    except OSError as exc:
        return errno.errorcode.get(exc.errno or 0, "OSError").encode()
    return b"WROTE"


def whoami(inp: ParserInput) -> bytes:
    del inp
    return f"{os.getuid()}:{os.getgid()}".encode()


def spin(inp: ParserInput) -> bytes:
    """Burn CPU forever."""
    del inp
    n = 0
    while True:
        n += 1


def sleep_forever(inp: ParserInput) -> bytes:
    """Use no CPU but never finish."""
    del inp
    time.sleep(3600)
    return b""


def hog_memory(inp: ParserInput) -> bytes:
    """Allocate and touch memory until the container limit kills it."""
    del inp
    blocks = []
    while True:
        blocks.append(bytearray(b"\x01") * (16 * 1024 * 1024))


def big_output(inp: ParserInput) -> bytes:
    del inp
    return b"x" * (2 * 1024 * 1024)


def noisy(inp: ParserInput) -> bytes:
    """Print to stdout and stderr; stdout must not corrupt the result frame."""
    del inp
    print("hello from stdout")
    print("hello from stderr", file=sys.stderr)
    return b"clean"


def raises(inp: ParserInput) -> bytes:
    del inp
    raise ValueError("boom")


def memory_error(inp: ParserInput) -> bytes:
    """Raise MemoryError the way a failed allocation inside the parser does."""
    del inp
    raise MemoryError


def os_error(inp: ParserInput) -> bytes:
    """An OSError of the parser's own making (not an unreadable sandbox input)."""
    del inp
    with open("/nonexistent/side-file", "rb") as fh:
        return fh.read()


def not_bytes(inp: ParserInput) -> bytes:
    del inp
    return "text"  # type: ignore[return-value]
