#!/usr/bin/env python3
"""
What a browser is told it may do with our pages.

The content policy lets a page run only the scripts this app serves. If a title or
a file name ever reached the page as code, the browser would refuse to run it.

- `style-src` allows inline styles: the interface library sets them all the time.
- `img-src` allows any https address: posters come from several outside sites.
- The settings block inside the page is JSON, which the browser never runs, so it
  needs no exception.
"""

from client_address import from_the_internet

CONTENT_POLICY = '; '.join((
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob: https:",
    "font-src 'self' data:",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
))

HEADERS = {
    'Content-Security-Policy': CONTENT_POLICY,
    'X-Frame-Options': 'DENY',
    'X-Content-Type-Options': 'nosniff',
    'Referrer-Policy': 'same-origin',
}

#: Always use https for this name. Sent only to a visitor who came in through a
#: tunnel: a browser applies it to every port of a name, and private ones have no
#: certificate.
HTTPS_ONLY = 'max-age=31536000'


def apply(response):
    """Put the headers on an answer. One a route has set itself stays."""
    for name, value in HEADERS.items():
        response.headers.setdefault(name, value)
    if from_the_internet():
        response.headers.setdefault('Strict-Transport-Security', HTTPS_ONLY)
    return response
