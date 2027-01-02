"""Writes down what a service of Munin does that it must not do here. Python loads it
at the start of every process, as sitecustomize.py (run_sample_host.sh puts it there).

One line in /watch/seen.txt for each: a name or address looked up or connected to that is
not a service of this project, and a module that belongs to a switched-off pack. The
network has no way out, so without this an attempt would only be a failed call somewhere.
What does not go through Python's own sockets is not seen, nor is the code people run in
the sandbox: it gets a clean environment, and no network at all.
"""
import ipaddress
import os
import socket
import sys

# The services Munin has here. Neo4j, GROBID and the web search are not among them.
OURS = {"", "localhost", "qdrant", "stub-llm", "sandbox", "retrieval", "api-gateway", os.uname().nodename}
# Of the answer checks. The other modules of the packs are in packs.py, from slice E4 on.
PACK_MODULES = {"bibref", "citecheck", "science_checks"}


def note(what: str) -> None:
    with open("/watch/seen.txt", "a") as f:
        f.write(f"{what} ({' '.join(sys.orig_argv)[:200]})\n")


def outside(host: object) -> bool:
    host = host.decode("ascii", "replace") if isinstance(host, bytes) else str(host or "")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host not in OURS
    if address.is_loopback or address.is_unspecified:
        return False
    # Private is not enough: somebody's database or proxy has such an address too.
    return host not in our_addresses()


def our_addresses() -> set[str]:
    found = set()
    for name in OURS - {""}:
        try:
            found.update(socket.gethostbyname_ex(name)[2])
        except OSError:
            pass    # not every service can see every other
    return found


def watch(event: str, args: tuple) -> None:
    if event in ("socket.getaddrinfo", "socket.gethostbyname") and outside(args[0]):
        note(f"looked up {args[0]}")
    elif event in ("socket.connect", "socket.sendto") and isinstance(args[1], tuple) and outside(args[1][0]):
        note(f"connected to {args[1][0]}")


class Imports:
    """Asked before every other finder, and finds nothing. The audit event `import` would
    miss importlib.import_module."""

    @staticmethod
    def find_spec(name: str, path: object = None, target: object = None) -> None:
        if name in PACK_MODULES:
            note(f"imported {name}")


if os.path.exists("/app/packs.py"):
    sys.path.insert(0, "/app")
    import packs
    sys.path.remove("/app")
    for name, pack in packs.PACKS.items():
        if not packs.on(name):
            PACK_MODULES |= getattr(pack, "modules", frozenset())
sys.addaudithook(watch)
sys.meta_path.insert(0, Imports)
