"""Hosts in URLs and next to ports."""
from __future__ import annotations


def url_host(host: str) -> str:
    """`host` as it goes into a URL or before a port: an IPv6 literal in exactly one pair of brackets ("::" ->
    "[::]", "[::1]" stays), any other host unchanged. Without them "{host}:{port}" is ambiguous for IPv6."""
    bare = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    return f"[{bare}]" if ":" in bare else bare
