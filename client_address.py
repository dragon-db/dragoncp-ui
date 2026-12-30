#!/usr/bin/env python3
"""
Who is calling, as far as it can be known.

Behind a tunnel that ends on this machine, every request from outside comes from
the loopback address. The provider of such a tunnel puts the visitor's own address
in `Cf-Connecting-Ip` and replaces whatever a visitor wrote there.
`X-Forwarded-For` is different: the visitor's own text is kept at the front of it,
so it is never read.

The header counts only on a request that came from this machine. Anyone on the
private network talks to the app directly and could write it themselves.

This is for the sign-in lockout and the activity trail. The webhook gate uses the
real other end of the connection on purpose: see webhook_auth.py.
"""

import ipaddress

from flask import request

VISITOR_HEADER = 'Cf-Connecting-Ip'


def _parsed(text: str):
    try:
        address = ipaddress.ip_address((text or '').strip())
    except ValueError:
        return None
    return getattr(address, 'ipv4_mapped', None) or address


def _visitor():
    """The address a tunnel gives for a visitor from outside, or None."""
    peer = _parsed(request.remote_addr or '')
    if peer is None or not peer.is_loopback:
        return None
    return _parsed(request.headers.get(VISITOR_HEADER, ''))


def from_the_internet() -> bool:
    """Whether this request came in through a tunnel, from outside."""
    return _visitor() is not None


def client_address() -> str:
    """The caller's address, or 'unknown'."""
    found = _visitor() or _parsed(request.remote_addr or '')
    return str(found) if found is not None else 'unknown'


def network_of(address: str) -> str:
    """What to count a caller by.

    One home connection owns a whole IPv6 /64, billions of addresses, so counting
    single ones would count nothing.
    """
    parsed = _parsed(address)
    if parsed is not None and parsed.version == 6:
        return str(ipaddress.ip_network((parsed, 64), strict=False))
    return address
