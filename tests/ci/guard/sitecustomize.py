"""The CI network guard (docs/CI.md): refuse, and record, every request
that would leave the machine. Standard library only.

Put this directory first on ``PYTHONPATH`` and set
``AIOS_NETWORK_GUARD=1``: every Python process then starts with the
guard installed (Python imports ``sitecustomize`` at startup), the
kernel and the harness included. ``AIOS_NETWORK_GUARD_LOG`` names a
file each refused request is appended to, one JSON line each, so a job
can fail when it is not empty. The test suites import it as
``tests.ci.guard.sitecustomize`` too and fail the test that made the
request (the conftests' ``_no_request_leaves`` fixtures).

Allowed: Unix sockets, loopback addresses (127.0.0.0/8, ::1) and the
names ``localhost`` and this machine's own name. Refused: a connection
or a send (``connect``, ``connect_ex``, ``sendto``, ``sendmsg``) to any
other address and a name lookup (``getaddrinfo``, ``gethostbyname``,
``gethostbyname_ex``, ``gethostbyaddr``, ``getnameinfo``) of any other
name: the lookup itself is a request. uvloop, which resolves and
connects in libuv past Python's ``socket``, is replaced by asyncio's
loop. A refused call raises ``ConnectionRefusedError`` (an ``OSError``,
which network code expects); code that swallows it is still caught by
the record.

What it does not cover: code that bypasses Python's ``socket`` module
(a C extension's own sockets, ``_socket`` used directly) and processes
that are not Python (curl, Docker, Neo4j, and Tier 2's Ollama server).
"""
import ipaddress
import json
import os
import socket
import threading
import time
import traceback

ENV = "AIOS_NETWORK_GUARD"
LOG_ENV = "AIOS_NETWORK_GUARD_LOG"

violations = []
_lock = threading.Lock()
_installed = False
_originals = {}


def _local_name(host) -> bool:
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode(errors="replace")
    host = str(host).strip().strip("[]").lower()
    if host in ("", "localhost", "localhost.localdomain", "0.0.0.0",
                "::", "ip6-localhost", "ip6-loopback"):
        return True
    try:
        return ipaddress.ip_address(host.split("%")[0]).is_loopback
    except ValueError:
        pass
    try:
        own = socket.gethostname().lower()
    except OSError:
        own = ""
    return host in (own, own.split(".")[0]) and bool(own)


def _address_local(family, address) -> bool:
    if family == getattr(socket, "AF_UNIX", object()):
        return True
    if isinstance(address, tuple) and address:
        return _local_name(address[0])
    if isinstance(address, (str, bytes)):  # a Unix path
        return True
    return False


def _refuse(kind: str, target) -> None:
    entry = {"time": time.time(), "pid": os.getpid(), "kind": kind,
             "target": repr(target),
             "stack": "".join(traceback.format_stack(limit=12)[:-2])}
    with _lock:
        violations.append(entry)
        path = os.environ.get(LOG_ENV)
        if path:
            try:
                with open(path, "a") as handle:
                    handle.write(json.dumps(entry) + "\n")
            except OSError:
                pass
    raise ConnectionRefusedError(
        f"network guard (docs/CI.md): {kind} {target!r} would leave this "
        "machine")


def _uvloop_off() -> None:
    """uvloop connects and resolves in libuv, past Python's ``socket``:
    under the guard its loop factories give asyncio's loop instead
    (uvicorn's ``--loop auto`` picks ``uvloop.new_event_loop``)."""
    try:
        import asyncio

        import uvloop
    except Exception:
        return
    _originals["uvloop"] = {name: getattr(uvloop, name) for name in
                            ("new_event_loop", "EventLoopPolicy",
                             "install", "run") if hasattr(uvloop, name)}
    uvloop.new_event_loop = asyncio.new_event_loop
    uvloop.EventLoopPolicy = asyncio.DefaultEventLoopPolicy
    uvloop.install = lambda: None
    uvloop.run = asyncio.run


def install() -> None:
    """Patch ``socket`` (and uvloop) for this process (idempotent)."""
    global _installed
    if _installed:
        return
    _installed = True
    sock = socket.socket
    _originals.update(
        connect=sock.connect, connect_ex=sock.connect_ex,
        sendto=sock.sendto, sendmsg=sock.sendmsg,
        getaddrinfo=socket.getaddrinfo,
        gethostbyname=socket.gethostbyname,
        gethostbyname_ex=socket.gethostbyname_ex,
        gethostbyaddr=socket.gethostbyaddr,
        getnameinfo=socket.getnameinfo)

    def connect(self, address):
        if not _address_local(self.family, address):
            _refuse("connect", address)
        return _originals["connect"](self, address)

    def connect_ex(self, address):
        if not _address_local(self.family, address):
            _refuse("connect", address)
        return _originals["connect_ex"](self, address)

    def sendto(self, data, *args):
        address = args[-1] if args else None
        if address is not None and not _address_local(self.family, address):
            _refuse("sendto", address)
        return _originals["sendto"](self, data, *args)

    def sendmsg(self, buffers, *args):
        address = args[2] if len(args) > 2 else None
        if address is not None and not _address_local(self.family, address):
            _refuse("sendmsg", address)
        return _originals["sendmsg"](self, buffers, *args)

    def by_name(kind):
        def lookup(host, *args, **kwargs):
            if not _local_name(host):
                _refuse(kind, host)
            return _originals[kind](host, *args, **kwargs)
        return lookup

    def getnameinfo(sockaddr, flags):
        if not _local_name(sockaddr[0] if sockaddr else None):
            _refuse("getnameinfo", sockaddr)
        return _originals["getnameinfo"](sockaddr, flags)

    sock.connect = connect
    sock.connect_ex = connect_ex
    sock.sendto = sendto
    sock.sendmsg = sendmsg
    for kind in ("getaddrinfo", "gethostbyname", "gethostbyname_ex",
                 "gethostbyaddr"):
        setattr(socket, kind, by_name(kind))
    socket.getnameinfo = getnameinfo
    _uvloop_off()


def uninstall() -> None:
    """Undo ``install`` (for the guard's own tests)."""
    global _installed
    if not _installed:
        return
    for name in ("connect", "connect_ex", "sendto", "sendmsg"):
        setattr(socket.socket, name, _originals[name])
    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex",
                 "gethostbyaddr", "getnameinfo"):
        setattr(socket, name, _originals[name])
    if "uvloop" in _originals:
        import uvloop
        for name, value in _originals.pop("uvloop").items():
            setattr(uvloop, name, value)
    _installed = False


def installed() -> bool:
    return _installed


if os.environ.get(ENV) == "1":
    install()
