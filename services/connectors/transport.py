#!/usr/bin/env python3
"""
The one place this application makes an outbound HTTP call.

Before this, six calls across five files each chose their own timeout, their
own retry policy (none), and their own way of reporting a failure — including
printing the response body next to the URL, which for a Discord webhook means
printing the credential.

Two rules hold here and nowhere else needs to know them:

  Nothing raises.  Every path — timeout, DNS failure, refused connection,
                   malformed response — returns a TransportResult. Callers are
                   background threads that must survive a service being down.

  Nothing leaks.   A URL is redacted before it reaches any string a caller
                   might log, store or render. A Discord webhook URL *is* the
                   credential; there is no separate token to hide. And a key is
                   never carried to another host: see `_ask`.
"""

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import urljoin, urlparse

import requests

import telemetry
from telemetry import meters

logger = logging.getLogger(__name__)

#: Statuses worth trying again. 429 is rate limiting; the 5xx set is the
#: service having a bad moment. A 4xx that is not 429 means the request was
#: wrong, and repeating it will not make it right.
DEFAULT_RETRY_ON: Tuple[int, ...] = (429, 500, 502, 503, 504)

#: One retry. Enough to survive a blip, few enough that a dead service does not
#: hold a dispatch worker for a minute.
DEFAULT_MAX_RETRIES = 1

DEFAULT_TIMEOUT = 10.0

#: However long the service asks us to wait, we wait at most this. Discord can
#: return a Retry-After of several minutes on a hard rate limit, and blocking a
#: shared worker that long would stall every other notification behind it.
MAX_RETRY_AFTER = 10.0

#: Response bodies are for diagnosis, not storage — `body` is capped so a
#: stored error or a log line stays a sentence rather than a document.
#:
#: The cap applies to the text kept for a human. It must NOT apply to the text
#: handed to a parser: a status document from Sonarr is 836 bytes, so capping
#: before parsing truncated it mid-object and every read came back as "not this
#: service". Parsing happens on the full response, in `_parse_json` below.
MAX_BODY_CHARS = 500


@dataclass(frozen=True)
class TransportResult:
    ok: bool
    status_code: Optional[int] = None
    body: str = ''
    #: Operator-facing, and already redacted.
    error: Optional[str] = None
    duration_ms: int = 0
    attempts: int = 1
    retry_after: Optional[float] = None
    #: The response parsed as JSON, from the *full* text rather than from the
    #: truncated `body`. None when there was nothing to parse or it was not
    #: JSON — the two cases callers already have to handle identically.
    parsed: Any = None
    #: Cookies the service set on this answer. qBittorrent signs a client in
    #: with one; its name differs between versions, so it is handed back whole.
    cookies: Dict[str, str] = field(default_factory=dict)

    @property
    def json(self) -> Any:
        """The response parsed as JSON, or None. Never raises.

        Prefers what was parsed from the whole response. Falls back to `body`
        so a result built by hand — in a test, or by a caller that only had the
        text — still behaves.
        """
        if self.parsed is not None:
            return self.parsed
        return _parse_json(self.body)


def _parse_json(text: str) -> Any:
    """`text` as JSON, or None. Never raises, and never truncates first."""
    if not text:
        return None
    try:
        import json as _json
        return _json.loads(text)
    except Exception:  # noqa: BLE001 - a non-JSON body is an ordinary outcome
        return None


def redact_url(url: str) -> str:
    """A URL as it may appear in a log, a stored error, or the UI.

    Scheme, host and the first two path segments survive — enough to say
    *which* service and *which* endpoint failed. Everything after that, and the
    whole query string, is replaced.

    `https://discord.com/api/webhooks/123456/lB9-secret` becomes
    `https://discord.com/api/webhooks/…`, which names the service without
    handing over the credential.
    """
    if not url:
        return ''
    try:
        parsed = urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            return '<invalid url>'
        segments = [s for s in (parsed.path or '').split('/') if s]
        kept = '/'.join(segments[:2])
        base = f"{parsed.scheme}://{parsed.netloc}"
        if not segments:
            return base
        suffix = '/…' if len(segments) > 2 or parsed.query else ''
        return f"{base}/{kept}{suffix}"
    except Exception:  # noqa: BLE001 - never let a log line fail the call
        return '<invalid url>'


def _parse_retry_after(value: Optional[str]) -> Optional[float]:
    """Seconds from a Retry-After header, when it is the seconds form.

    The HTTP-date form is legal and unused by every service here; treating it
    as absent falls back to sending again immediately, which the retry cap
    already bounds.
    """
    if not value:
        return None
    try:
        seconds = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return max(0.0, seconds)


#: Redirects followed within one host, such as http to https.
MAX_REDIRECTS = 3


def _ask(method: str, url: str, **options: Any) -> Any:
    """One request, following a redirect only where it is safe.

    `requests` would follow it anywhere with our key header still attached, and
    would turn a change into a plain read that then "works". So a redirect is
    followed only to the same host, and only when the method stays the same. Any
    other one is handed back as it came, and reported as a failure.
    """
    response = requests.request(method, url, allow_redirects=False, **options)
    for _ in range(MAX_REDIRECTS):
        status = response.status_code
        keeps_method = method in ('GET', 'HEAD') or status in (307, 308)
        if status not in (301, 302, 303, 307, 308) or not keeps_method:
            break
        location = (response.headers.get('Location') or '').strip()
        target = urljoin(url, location)
        if (not location or urlparse(target).scheme not in ('http', 'https')
                or urlparse(target).hostname != urlparse(url).hostname):
            break
        response.close()
        url = target
        response = requests.request(method, url, allow_redirects=False, **options)
    return response


#: A part of a path that is a word of the service's own API.
_PLAIN = re.compile(r'^(?:v\d|(?![0-9a-fA-F]{8,}$)[A-Za-z][A-Za-z_-]{0,29})$')

#: Says no to a good HTTP answer, in one of the words of `telemetry/reasons.py`, or ''.
Judge = Callable[[Any], str]


def operation(method: str, path: str) -> str:
    """
    What was asked, for the numbers that are kept for good: `GET /api/v3/series/*`.

    Pass the adapter's own path, never a whole address: a key can be in one. What is no
    plain word becomes `*`, or every title would be a row of its own.
    """
    parts = path.partition('?')[0].split('/')
    return f"{method.upper()} {'/'.join(p if not p or _PLAIN.match(p) else '*' for p in parts)}"


def send(method: str, url: str, *, service: str, operation: str = '',
         judge: Optional[Judge] = None, **options: Any) -> TransportResult:
    """
    Make one outbound request and say what happened. Options: see `_send`.

    `service` is who is asked, as `telemetry/services.py` names it. Every call is
    counted under it and under `operation`, and a line about it carries its tag.
    `judge` only changes how the call is counted, not what the caller gets.
    """
    with telemetry.working_on(service=service):
        result = _send(method, url, **options)
        _count(service, method, url, result, operation, judge)
    return result


def _count(service: str, method: str, url: str, result: Any, operation: str = '',
           judge: Optional[Judge] = None, ms: Optional[int] = None) -> None:
    """Count one call. A line only when it is news: a dead service is asked every few seconds."""
    said_no = ''
    if result.ok and judge is not None:
        try:
            said_no = judge(result)
        except Exception:  # noqa: BLE001 - how a call is counted never changes the call
            logger.exception('Could not judge an answer of %s', service)
    news = meters.called(service, ok=result.ok, status=result.status_code,
                         ms=result.duration_ms if ms is None else ms, error=result.error,
                         operation=operation, said_no=said_no)
    meters.asked_again(service, getattr(result, 'attempts', 1) - 1, operation)
    if not result.ok:
        logger.log(logging.WARNING if news else logging.DEBUG, "Outbound %s %s failed: %s",
                   method.upper(), redact_url(url), result.error)


def _send(method: str, url: str, *,
         json: Optional[Any] = None,
         data: Optional[Any] = None,
         headers: Optional[Dict[str, str]] = None,
         cookies: Optional[Dict[str, str]] = None,
         timeout: float = DEFAULT_TIMEOUT,
         retry_on: Tuple[int, ...] = DEFAULT_RETRY_ON,
         max_retries: int = DEFAULT_MAX_RETRIES,
         retry_unanswered: bool = True,
         expect: Tuple[int, ...] = ()) -> TransportResult:
    """Make one outbound request and say what happened.

    Args:
        retry_unanswered: Whether to ask again when the service was reached but did
            not answer in time. False for anything that must not happen twice.
        expect: Statuses that count as success. Empty means "any 2xx", which is
            what most services mean. Discord's webhook endpoint answers 204 and
            nothing else, so its adapter passes it explicitly.
    """
    safe_url = redact_url(url)
    started = time.monotonic()
    total_attempts = max(1, max_retries + 1)
    last = TransportResult(
        ok=False, error=f"Request to {safe_url} was never attempted",
    )

    for attempts in range(1, total_attempts + 1):
        retryable = True
        try:
            response = _ask(
                method.upper(), url,
                json=json, data=data, headers=headers, timeout=timeout,
                cookies=cookies,
            )
        except requests.Timeout as exc:
            last = TransportResult(
                ok=False,
                error=f"{safe_url} did not answer within {timeout:.0f}s",
                duration_ms=_elapsed_ms(started), attempts=attempts,
            )
            retryable = retry_unanswered or isinstance(exc, requests.ConnectTimeout)
        except requests.ConnectionError:
            last = TransportResult(
                ok=False,
                error=f"Could not reach {safe_url}",
                duration_ms=_elapsed_ms(started), attempts=attempts,
            )
        except Exception as exc:  # noqa: BLE001 - the whole point is not raising
            # Deliberately does not interpolate the exception's own repr, which
            # for a requests exception embeds the full URL.
            last = TransportResult(
                ok=False,
                error=f"Request to {safe_url} failed: {type(exc).__name__}",
                duration_ms=_elapsed_ms(started), attempts=attempts,
            )
        else:
            status = response.status_code
            text = response.text or ''
            # Parsed before the cap, kept after it. An error document is worth
            # parsing too — a service that explains itself in JSON should not
            # be readable only when its answer is short.
            parsed = _parse_json(text)
            body = text[:MAX_BODY_CHARS]
            ok = (status in expect) if expect else (200 <= status < 300)
            retry_after = _parse_retry_after(response.headers.get('Retry-After'))

            if ok:
                return TransportResult(
                    ok=True, status_code=status, body=body, parsed=parsed,
                    duration_ms=_elapsed_ms(started), attempts=attempts,
                    cookies=_cookies_of(response),
                )

            last = TransportResult(
                ok=False, status_code=status, body=body, parsed=parsed,
                error=_describe_status(safe_url, status, retry_after),
                duration_ms=_elapsed_ms(started), attempts=attempts,
                retry_after=retry_after,
            )
            retryable = status in retry_on

        if not retryable or attempts == total_attempts:
            break

        # Only the status path sets a wait; a refused connection is retried
        # straight away, since there is nobody to have asked us to wait.
        if last.retry_after:
            time.sleep(min(last.retry_after, MAX_RETRY_AFTER))

    return last


@dataclass(frozen=True)
class BytesResult:
    """A binary answer — an image — or why there is none."""

    ok: bool
    status_code: Optional[int] = None
    content: bytes = b''
    content_type: str = ''
    error: Optional[str] = None


def fetch_bytes(url: str, *, service: str, operation: str = '', **options: Any) -> BytesResult:
    """GET something that is not text. Counted like `send`; options: see `_fetch_bytes`."""
    started = time.monotonic()
    with telemetry.working_on(service=service):
        result = _fetch_bytes(url, **options)
        _count(service, 'GET', url, result, operation, ms=_elapsed_ms(started))
    return result


def _fetch_bytes(url: str, *, headers: Optional[Dict[str, str]] = None,
                timeout: float = DEFAULT_TIMEOUT,
                max_bytes: int = 5 * 1024 * 1024) -> BytesResult:
    """GET something that is not text, capped at `max_bytes`. Never raises.

    No retry: a missing poster is drawn as a placeholder, and asking twice
    would only make the page wait longer for the same blank.
    """
    safe_url = redact_url(url)
    try:
        with _ask('GET', url, headers=headers, timeout=timeout, stream=True) as response:
            if not 200 <= response.status_code < 300:
                return BytesResult(False, status_code=response.status_code,
                                   error=_describe_status(safe_url, response.status_code, None))
            chunks, size = [], 0
            for chunk in response.iter_content(64 * 1024):
                size += len(chunk)
                if size > max_bytes:
                    return BytesResult(False, status_code=response.status_code,
                                       error=f"{safe_url} sent more than {max_bytes} bytes")
                chunks.append(chunk)
            return BytesResult(True, status_code=response.status_code, content=b''.join(chunks),
                               content_type=response.headers.get('Content-Type', ''))
    except requests.Timeout:
        return BytesResult(False, error=f"{safe_url} did not answer within {timeout:.0f}s")
    except requests.ConnectionError:
        return BytesResult(False, error=f"Could not reach {safe_url}")
    except Exception as exc:  # noqa: BLE001 - the whole point is not raising
        return BytesResult(False, error=f"Request to {safe_url} failed: {type(exc).__name__}")


@dataclass(frozen=True)
class DownloadResult:
    """A release file, or the magnet link the service redirected to instead."""

    ok: bool
    status_code: Optional[int] = None
    content: bytes = b''
    content_type: str = ''
    filename: str = ''
    #: Set instead of `content` when the answer was a redirect to `magnet:`.
    magnet: str = ''
    error: Optional[str] = None


#: Redirects followed by hand before giving up. Prowlarr answers a download
#: with the file, a redirect to a magnet link, or (for an indexer set to
#: redirect) a hop to the tracker's own download address.
MAX_DOWNLOAD_HOPS = 3


def fetch_download(url: str, *, service: str, operation: str = '', **options: Any) -> DownloadResult:
    """GET a release file. Counted like `send`; options: see `_fetch_download`."""
    started = time.monotonic()
    with telemetry.working_on(service=service):
        result = _fetch_download(url, **options)
        _count(service, 'GET', url, result, operation, ms=_elapsed_ms(started))
    return result


def _fetch_download(url: str, *, headers: Optional[Dict[str, str]] = None,
                   timeout: float = DEFAULT_TIMEOUT,
                   max_bytes: int = 10 * 1024 * 1024) -> DownloadResult:
    """GET a .torrent or .nzb, or the magnet link it redirects to. Never raises.

    Redirects are followed by hand because `requests` cannot follow one to
    `magnet:`, and that redirect is the answer rather than a failure. Headers
    are only sent to the first address: a hop to a tracker must not carry the
    service's API key with it.
    """
    current = url
    send_headers = headers
    for _ in range(MAX_DOWNLOAD_HOPS + 1):
        safe_url = redact_url(current)
        try:
            with requests.get(current, headers=send_headers, timeout=timeout,
                              stream=True, allow_redirects=False) as response:
                status = response.status_code
                if 300 <= status < 400:
                    location = (response.headers.get('Location') or '').strip()
                    if location.lower().startswith('magnet:'):
                        return DownloadResult(True, status_code=status, magnet=location)
                    if not location.lower().startswith(('http://', 'https://')):
                        return DownloadResult(False, status_code=status,
                                              error=f"{safe_url} redirected somewhere unusable")
                    current, send_headers = location, None
                    continue
                if not 200 <= status < 300:
                    return DownloadResult(False, status_code=status,
                                          error=_describe_status(safe_url, status, None))
                chunks, size = [], 0
                for chunk in response.iter_content(64 * 1024):
                    size += len(chunk)
                    if size > max_bytes:
                        return DownloadResult(False, status_code=status,
                                              error=f"{safe_url} sent more than {max_bytes} bytes")
                    chunks.append(chunk)
                return DownloadResult(
                    True, status_code=status, content=b''.join(chunks),
                    content_type=response.headers.get('Content-Type', ''),
                    filename=_disposition_filename(response.headers.get('Content-Disposition', '')),
                )
        except requests.Timeout:
            return DownloadResult(False, error=f"{safe_url} did not answer within {timeout:.0f}s")
        except requests.ConnectionError:
            return DownloadResult(False, error=f"Could not reach {safe_url}")
        except Exception as exc:  # noqa: BLE001 - the whole point is not raising
            return DownloadResult(False, error=f"Request to {safe_url} failed: {type(exc).__name__}")
    return DownloadResult(False, error=f"{redact_url(url)} redirected too many times")


def _cookies_of(response: Any) -> Dict[str, str]:
    """The cookies an answer set, by name. Never raises."""
    try:
        return {str(name): str(value) for name, value in response.cookies.items()}
    except Exception:  # noqa: BLE001 - a stand-in response in a test may have none
        return {}


def _disposition_filename(header: str) -> str:
    """The file name a Content-Disposition header gives, or ''."""
    for part in (header or '').split(';'):
        key, _, value = part.strip().partition('=')
        if key.lower() == 'filename' and value:
            return value.strip().strip('"')
    return ''


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _describe_status(safe_url: str, status: int, retry_after: Optional[float]) -> str:
    """A failed status in words an operator can act on."""
    if status == 429:
        if retry_after:
            return f"{safe_url} is rate-limiting; try again in {retry_after:.0f}s"
        return f"{safe_url} is rate-limiting"
    if status in (401, 403):
        return f"{safe_url} rejected the credentials ({status})"
    if 300 <= status < 400:
        return (f"{safe_url} sends us on to another address ({status}). "
                "Save the address it really answers at")
    if status == 404:
        return f"{safe_url} does not exist (404) — it may have been deleted"
    if 500 <= status < 600:
        return f"{safe_url} returned a server error ({status})"
    return f"{safe_url} returned {status}"
